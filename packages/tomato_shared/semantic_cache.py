"""Conservative team-scoped exact + pgvector semantic cache.

Important note:
Cosine similarity thresholds alone DO NOT guarantee identical user intent.
To minimize false hits, this cache:
1. Requires exact context-hash agreement (team ID, system prompt, prompt version,
   route, strategy, model, generation params, guardrail policy version).
2. Excludes tool-enabled, structured-output, streaming, chaos, multi-turn,
   short/ambiguous, dynamic/temporal, personalized, and identifier-heavy inputs.
3. Requires exact agreement on negation/polarity tokens and numeric/code tokens
   before accepting a semantic match.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from tomato_shared.models import CacheMetricEvent, SemanticCacheEntry

_NEGATION_TOKENS = frozenset({
    "no", "not", "never", "none", "nothing", "neither", "nor", "without", "except",
    "dont", "don't", "doesnt", "doesn't", "didnt", "didn't", "wont", "won't",
    "wouldnt", "wouldn't", "cant", "can't", "cannot", "couldnt", "couldn't",
    "shouldnt", "shouldn't", "isnt", "isn't", "arent", "aren't", "wasnt", "wasn't",
    "werent", "weren't", "avoid", "exclude", "false", "disable", "disabled",
})
_IDENTIFIER_RE = re.compile(
    r"(?:\b(?:ord|inv|txn|ref|usr|cust|ticket|id)[-_#:]?\d[\w-]*\b|#\d+|\b\d{4,}\b|"
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b)",
    re.IGNORECASE,
)
_NUMBER_RE = re.compile(r"\b\d+(?:\.\d+)?\b")
_DYNAMIC_WORDS_RE = re.compile(
    r"\b(?:today|tonight|now|yesterday|tomorrow|current|currently|latest|live|"
    r"right now|this week|this month|weather|stock price|my order|my account|"
    r"my refund|order status|track my|where is my)\b",
    re.IGNORECASE,
)
_TOKEN_RE = re.compile(r"[a-zA-Z0-9']+")


class Embedder(Protocol):
    def encode(self, texts: list[str]) -> list[list[float]]: ...


@dataclass
class CacheLookupResult:
    hit: bool
    match_type: str  # "exact" | "semantic" | "miss" | "bypass"
    entry_id: uuid.UUID | None = None
    response: dict[str, Any] | None = None
    similarity: float | None = None
    latency_ms: float = 0.0
    saved_reference_micro_inr: int = 0
    reason: str = ""


def _extract_query_text(messages: list[dict[str, Any]]) -> str | None:
    user_messages = [m for m in messages if isinstance(m, dict) and m.get("role") == "user"]
    if len(user_messages) != 1:
        return None
    content = user_messages[0].get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = [p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") in {None, "text"}]
        return " ".join(p.strip() for p in parts if p).strip() or None
    return None


def _normalize_query(text: str) -> str:
    return re.sub(r"\s+", " ", text.casefold()).strip()


def _polarity_signature(text: str) -> tuple[str, ...]:
    tokens = [tok.casefold() for tok in _TOKEN_RE.findall(text)]
    return tuple(sorted({tok for tok in tokens if tok in _NEGATION_TOKENS}))


def _numeric_signature(text: str) -> tuple[str, ...]:
    return tuple(sorted(set(_NUMBER_RE.findall(text))))


def check_cache_eligibility(
    payload: dict[str, Any],
    *,
    chaos_active: bool = False,
    disable_cache: bool = False,
) -> tuple[bool, str | None, str]:
    """Return (eligible, normalized_query, reason)."""
    if disable_cache:
        return False, None, "cache_disabled"
    if chaos_active:
        return False, None, "chaos_bypass"
    if payload.get("stream"):
        return False, None, "streaming_bypass"
    if payload.get("tools") or payload.get("tool_choice"):
        return False, None, "tools_excluded"
    if payload.get("response_format"):
        return False, None, "structured_output_excluded"
    messages = payload.get("messages") or []
    if any(isinstance(m, dict) and (m.get("role") == "tool" or m.get("tool_calls")) for m in messages):
        return False, None, "tool_history_excluded"

    # Multi-turn conversations (more than 1 user/assistant exchange) are excluded.
    if any(isinstance(m, dict) and m.get("role") == "assistant" for m in messages):
        return False, None, "multi_turn_excluded"

    query = _extract_query_text(messages)
    if not query:
        return False, None, "non_single_user_query"
    if len(query) < 12 or len(query.split()) < 3:
        return False, None, "short_or_ambiguous_query"
    if _IDENTIFIER_RE.search(query):
        return False, None, "identifier_specific_query"
    if _DYNAMIC_WORDS_RE.search(query):
        return False, None, "dynamic_or_personalized_query"
    return True, _normalize_query(query), "eligible"


def build_context_hash(
    *,
    team_id: uuid.UUID,
    payload: dict[str, Any],
    route: str,
    strategy: str,
    requested_model: str,
    guardrail_policy_version: int,
    prompt_version: str | None = None,
) -> str:
    system_messages = [
        m for m in (payload.get("messages") or [])
        if isinstance(m, dict) and m.get("role") in {"system", "developer"}
    ]
    gen_params = {
        k: payload.get(k)
        for k in ("temperature", "top_p", "max_tokens", "max_completion_tokens", "stop")
        if payload.get(k) is not None
    }
    material = {
        "team_id": str(team_id),
        "system_messages": system_messages,
        "prompt_version": prompt_version or "",
        "route": route,
        "strategy": strategy,
        "requested_model": requested_model,
        "generation_params": gen_params,
        "guardrail_policy_version": guardrail_policy_version,
    }
    canonical = json.dumps(material, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_exact_key(context_hash: str, normalized_query: str) -> str:
    raw = f"{context_hash}::{normalized_query}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def cosine_similarity(vec_a: list[float], vec_b: list[float]) -> float:
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return -1.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a == 0.0 or norm_b == 0.0:
        return -1.0
    return dot / (norm_a * norm_b)


async def _embed_async(embedder: Embedder | None, text: str) -> list[float] | None:
    if embedder is None:
        return None
    vectors = await asyncio.to_thread(embedder.encode, [text])
    return vectors[0] if vectors else None


def _is_expired(expires_at: datetime | None, now: datetime) -> bool:
    if expires_at is None:
        return True
    exp = expires_at if expires_at.tzinfo is not None else expires_at.replace(tzinfo=timezone.utc)
    return exp <= now


async def record_cache_metric(
    session: AsyncSession,
    *,
    team_id: uuid.UUID,
    match_type: str,
    latency_ms: float,
    similarity: float | None = None,
    saved_reference_micro_inr: int = 0,
    reason: str = "",
) -> None:
    if not hasattr(session, "add") or not hasattr(session, "commit"):
        return
    session.add(
        CacheMetricEvent(
            team_id=team_id,
            match_type=match_type,
            latency_ms=latency_ms,
            similarity=similarity,
            saved_reference_micro_inr=saved_reference_micro_inr,
            reason=reason[:120],
        )
    )
    await session.commit()


async def lookup_cache(
    session: AsyncSession,
    embedder: Embedder | None,
    *,
    team_id: uuid.UUID,
    payload: dict[str, Any],
    context_hash: str,
    normalized_query: str,
    similarity_threshold: float,
    now: datetime | None = None,
) -> CacheLookupResult:
    started = time.perf_counter()
    current_time = now or datetime.now(timezone.utc)
    exact_key = build_exact_key(context_hash, normalized_query)

    # 1. Exact-match lookup (always precedes embedding inference).
    exact_entry = await session.scalar(
        select(SemanticCacheEntry).where(
            SemanticCacheEntry.team_id == team_id,
            SemanticCacheEntry.exact_key == exact_key,
        )
    )
    if exact_entry is not None and not _is_expired(exact_entry.expires_at, current_time):
        exact_entry.hit_count = (exact_entry.hit_count or 0) + 1
        await session.commit()
        latency_ms = (time.perf_counter() - started) * 1000.0
        saved = exact_entry.reference_cost_micro_inr or 0
        await record_cache_metric(
            session,
            team_id=team_id,
            match_type="exact",
            latency_ms=latency_ms,
            similarity=1.0,
            saved_reference_micro_inr=saved,
            reason="exact_hit",
        )
        return CacheLookupResult(
            hit=True,
            match_type="exact",
            entry_id=exact_entry.id,
            response=dict(exact_entry.response_payload),
            similarity=1.0,
            latency_ms=latency_ms,
            saved_reference_micro_inr=saved,
            reason="exact_hit",
        )

    # 2. Embedding similarity lookup (strictly tenant + context scoped).
    query_vec = await _embed_async(embedder, normalized_query)
    if query_vec is None:
        latency_ms = (time.perf_counter() - started) * 1000.0
        await record_cache_metric(
            session, team_id=team_id, match_type="miss", latency_ms=latency_ms, reason="no_embedder"
        )
        return CacheLookupResult(hit=False, match_type="miss", latency_ms=latency_ms, reason="no_embedder")

    query_polarity = _polarity_signature(normalized_query)
    query_numbers = _numeric_signature(normalized_query)

    dialect_name = session.bind.dialect.name if session.bind is not None else ""
    best_entry: SemanticCacheEntry | None = None
    best_sim = -1.0

    if dialect_name == "postgresql":
        from pgvector.sqlalchemy import Vector
        from sqlalchemy import cast

        distance = cast(SemanticCacheEntry.embedding, Vector(384)).cosine_distance(query_vec)
        stmt = (
            select(SemanticCacheEntry, distance.label("dist"))
            .where(
                SemanticCacheEntry.team_id == team_id,
                SemanticCacheEntry.context_hash == context_hash,
                SemanticCacheEntry.expires_at > current_time,
                SemanticCacheEntry.embedding.is_not(None),
            )
            .order_by(distance.asc())
            .limit(5)
        )
        rows = (await session.execute(stmt)).all()
        for entry, dist in rows:
            sim = 1.0 - float(dist)
            if sim < similarity_threshold:
                continue
            if _polarity_signature(entry.normalized_query) != query_polarity:
                continue
            if _numeric_signature(entry.normalized_query) != query_numbers:
                continue
            best_entry = entry
            best_sim = sim
            break
    else:
        candidates = (
            await session.scalars(
                select(SemanticCacheEntry).where(
                    SemanticCacheEntry.team_id == team_id,
                    SemanticCacheEntry.context_hash == context_hash,
                )
            )
        ).all()
        for entry in candidates:
            if _is_expired(entry.expires_at, current_time):
                continue
            if not entry.embedding:
                continue
            sim = cosine_similarity(query_vec, list(entry.embedding))
            if sim < similarity_threshold:
                continue
            if _polarity_signature(entry.normalized_query) != query_polarity:
                continue
            if _numeric_signature(entry.normalized_query) != query_numbers:
                continue
            if sim > best_sim:
                best_sim = sim
                best_entry = entry

    latency_ms = (time.perf_counter() - started) * 1000.0
    if best_entry is not None:
        best_entry.hit_count = (best_entry.hit_count or 0) + 1
        await session.commit()
        saved = best_entry.reference_cost_micro_inr or 0
        await record_cache_metric(
            session,
            team_id=team_id,
            match_type="semantic",
            latency_ms=latency_ms,
            similarity=best_sim,
            saved_reference_micro_inr=saved,
            reason="semantic_hit",
        )
        return CacheLookupResult(
            hit=True,
            match_type="semantic",
            entry_id=best_entry.id,
            response=dict(best_entry.response_payload),
            similarity=best_sim,
            latency_ms=latency_ms,
            saved_reference_micro_inr=saved,
            reason="semantic_hit",
        )

    await record_cache_metric(
        session, team_id=team_id, match_type="miss", latency_ms=latency_ms, reason="below_threshold_or_empty"
    )
    return CacheLookupResult(
        hit=False,
        match_type="miss",
        latency_ms=latency_ms,
        reason="below_threshold_or_empty",
    )


async def store_cache_entry(
    session: AsyncSession,
    embedder: Embedder | None,
    *,
    team_id: uuid.UUID,
    context_hash: str,
    normalized_query: str,
    response_payload: dict[str, Any],
    provider: str,
    model: str,
    prompt_version: str | None,
    reference_cost_micro_inr: int | None,
    ttl_seconds: int,
    now: datetime | None = None,
) -> SemanticCacheEntry | None:
    if not hasattr(session, "add") or not hasattr(session, "commit"):
        return None
    current_time = now or datetime.now(timezone.utc)
    expires_at = current_time + timedelta(seconds=max(1, ttl_seconds))
    exact_key = build_exact_key(context_hash, normalized_query)
    embedding = await _embed_async(embedder, normalized_query)

    existing = await session.scalar(
        select(SemanticCacheEntry).where(
            SemanticCacheEntry.team_id == team_id,
            SemanticCacheEntry.exact_key == exact_key,
        )
    )
    if existing is not None:
        existing.response_payload = response_payload
        existing.embedding = embedding
        existing.provider = provider
        existing.model = model
        existing.prompt_version = prompt_version
        existing.reference_cost_micro_inr = reference_cost_micro_inr
        existing.expires_at = expires_at
        await session.commit()
        return existing

    entry = SemanticCacheEntry(
        team_id=team_id,
        context_hash=context_hash,
        exact_key=exact_key,
        normalized_query=normalized_query,
        embedding=embedding,
        response_payload=response_payload,
        provider=provider,
        model=model,
        prompt_version=prompt_version,
        reference_cost_micro_inr=reference_cost_micro_inr,
        hit_count=0,
        expires_at=expires_at,
    )
    session.add(entry)
    await session.commit()
    return entry


async def get_cache_analytics(
    session: AsyncSession,
    *,
    team_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    stmt_events = select(
        CacheMetricEvent.match_type,
        func.count(CacheMetricEvent.id),
        func.coalesce(func.avg(CacheMetricEvent.latency_ms), 0.0),
        func.coalesce(func.sum(CacheMetricEvent.saved_reference_micro_inr), 0),
    )
    stmt_entries = select(func.count(SemanticCacheEntry.id)).where(
        SemanticCacheEntry.expires_at > datetime.now(timezone.utc)
    )
    if team_id is not None:
        stmt_events = stmt_events.where(CacheMetricEvent.team_id == team_id)
        stmt_entries = stmt_entries.where(SemanticCacheEntry.team_id == team_id)
    rows = (await session.execute(stmt_events.group_by(CacheMetricEvent.match_type))).all()
    counts = {row[0]: int(row[1]) for row in rows}
    avg_latencies = {row[0]: float(row[2]) for row in rows}
    saved_micro = sum(int(row[3]) for row in rows)
    exact_hits = counts.get("exact", 0)
    semantic_hits = counts.get("semantic", 0)
    misses = counts.get("miss", 0)
    bypasses = counts.get("bypass", 0)
    lookups = exact_hits + semantic_hits + misses
    active_entries = int((await session.scalar(stmt_entries)) or 0)
    return {
        "exact_hits": exact_hits,
        "semantic_hits": semantic_hits,
        "total_hits": exact_hits + semantic_hits,
        "misses": misses,
        "bypasses": bypasses,
        "hit_rate": ((exact_hits + semantic_hits) / lookups) if lookups > 0 else 0.0,
        "avg_exact_latency_ms": avg_latencies.get("exact"),
        "avg_semantic_latency_ms": avg_latencies.get("semantic"),
        "saved_reference_micro_inr": saved_micro,
        "active_entries": active_entries,
        "cost_basis": "reference",
    }
