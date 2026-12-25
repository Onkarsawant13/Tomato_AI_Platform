"""Phase 4 semantic cache tests: similarity, isolation, negation, order IDs, TTL, prompt versions, chaos bypass."""

import math
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from gateway_app.main import app as gateway_app
from gateway_app import routes as gateway_routes
from tomato_shared.models import SemanticCacheEntry, Team
from tomato_shared.semantic_cache import (
    build_context_hash,
    check_cache_eligibility,
    get_cache_analytics,
    lookup_cache,
    store_cache_entry,
)


class DeterministicFakeEmbedder:
    """Deterministic unit-vector embedder simulating sentence-transformers without downloads."""

    def __init__(self, mapping):
        self.mapping = mapping
        self.calls = 0

    def _normalize(self, vec):
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def encode(self, texts):
        self.calls += 1
        out = []
        for text in texts:
            key = text.lower().strip()
            vec = self.mapping.get(key)
            if vec is None:
                # Fallback orthogonal hash vector
                vec = [0.0, 0.0, 0.0, 1.0]
            out.append(self._normalize(vec))
        return out


class CountingProvider:
    def __init__(self, name="groq"):
        self.name = name
        self.model = "openai/gpt-oss-20b"
        self.calls = 0

    def supports_request(self, _req):
        return True

    async def complete(self, _req):
        self.calls += 1
        return {
            "id": f"cmpl-{self.calls}",
            "object": "chat.completion",
            "model": self.model,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": f"answer-{self.calls}"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
        }

    async def stream(self, _req):
        if False:
            yield {}


class FakeRegistry:
    def __init__(self, providers):
        self.providers = providers
        self.prices = {"gemini": (0.30, 2.50), "groq": (0.17, 0.36)}
        self.reference_price_sources = {"gemini": "src", "groq": "src"}

    def configured(self):
        return self.providers

    def order_by_configured_cost(self, candidates, _req=None):
        return list(candidates)


async def _create_team(control, sessions, **body):
    from tomato_shared.models import ApiKey
    from tomato_shared.security import hash_api_key

    res = await control.post("/api/eval/team", json=body)
    api_key = res.json()["api_key"]
    digest = hash_api_key(api_key, "")
    async with sessions() as session:
        key_row = await session.scalar(select(ApiKey).where(ApiKey.key_hash == digest))
        team = await session.get(Team, key_row.team_id)
    return api_key, team


def test_eligibility_excludes_tools_schema_ids_dynamic_and_short_queries():
    assert check_cache_eligibility({"messages": [{"role": "user", "content": "What is the standard return window policy?"}]})[0]
    assert not check_cache_eligibility({"messages": [{"role": "user", "content": "hello"}]})[0]
    assert not check_cache_eligibility({"messages": [{"role": "user", "content": "Check status for order ORD-12345 please"}]})[0]
    assert not check_cache_eligibility({"messages": [{"role": "user", "content": "What is the weather in Mumbai today?"}]})[0]
    assert not check_cache_eligibility({"messages": [{"role": "user", "content": "What is the standard return window policy?"}], "tools": [{"type": "function"}]})[0]
    assert not check_cache_eligibility({"messages": [{"role": "user", "content": "What is the standard return window policy?"}], "response_format": {"type": "json_object"}})[0]
    assert not check_cache_eligibility({"messages": [{"role": "user", "content": "What is the standard return window policy?"}]}, chaos_active=True)[0]


@pytest.mark.asyncio
async def test_semantic_hit_miss_negation_order_id_isolation_ttl_and_prompt_version(clients):
    control, _, sessions = clients
    _, team_a = await _create_team(control, sessions)
    _, team_b = await _create_team(control, sessions)

    embedder = DeterministicFakeEmbedder({
        "explain the standard refund policy clearly": [1.0, 0.0, 0.0, 0.0],
        "please explain the standard refund policy": [0.98, 0.18, 0.0, 0.0],  # cosine ~0.983 -> HIT
        "do not explain the standard refund policy": [0.99, 0.10, 0.0, 0.0],  # high sim, DIFFERENT negation -> MISS!
        "what is the refund policy for batch 1": [0.99, 0.05, 0.0, 0.0],
        "what is the refund policy for batch 2": [0.99, 0.05, 0.0, 0.0],  # high sim, DIFFERENT number -> MISS!
        "describe how database sharding works": [0.0, 1.0, 0.0, 0.0],  # orthogonal -> MISS!
    })
    payload = {"messages": [{"role": "user", "content": "explain the standard refund policy clearly"}]}
    ctx_a_v1 = build_context_hash(
        team_id=team_a.id, payload=payload, route="default", strategy="cheapest",
        requested_model="auto", guardrail_policy_version=1, prompt_version="v1",
    )
    ctx_a_v2 = build_context_hash(
        team_id=team_a.id, payload=payload, route="default", strategy="cheapest",
        requested_model="auto", guardrail_policy_version=1, prompt_version="v2",
    )
    ctx_b_v1 = build_context_hash(
        team_id=team_b.id, payload=payload, route="default", strategy="cheapest",
        requested_model="auto", guardrail_policy_version=1, prompt_version="v1",
    )
    now = datetime.now(timezone.utc)
    response = {"id": "c1", "choices": [{"message": {"role": "assistant", "content": "7-day refund"}}]}

    async with sessions() as session:
        await store_cache_entry(
            session, embedder,
            team_id=team_a.id, context_hash=ctx_a_v1,
            normalized_query="explain the standard refund policy clearly",
            response_payload=response, provider="groq", model="openai/gpt-oss-20b",
            prompt_version="v1", reference_cost_micro_inr=1200, ttl_seconds=60, now=now,
        )
        await store_cache_entry(
            session, embedder,
            team_id=team_a.id, context_hash=ctx_a_v1,
            normalized_query="what is the refund policy for batch 1",
            response_payload=response, provider="groq", model="openai/gpt-oss-20b",
            prompt_version="v1", reference_cost_micro_inr=1200, ttl_seconds=60, now=now,
        )

        # 1. Exact hit
        r_exact = await lookup_cache(
            session, embedder, team_id=team_a.id, payload=payload, context_hash=ctx_a_v1,
            normalized_query="explain the standard refund policy clearly", similarity_threshold=0.92, now=now,
        )
        assert r_exact.hit and r_exact.match_type == "exact"

        # 2. Semantic hit
        r_sem = await lookup_cache(
            session, embedder, team_id=team_a.id, payload=payload, context_hash=ctx_a_v1,
            normalized_query="please explain the standard refund policy", similarity_threshold=0.92, now=now,
        )
        assert r_sem.hit and r_sem.match_type == "semantic" and r_sem.similarity > 0.92

        # 3. Negation guard prevents false hit
        r_neg = await lookup_cache(
            session, embedder, team_id=team_a.id, payload=payload, context_hash=ctx_a_v1,
            normalized_query="do not explain the standard refund policy", similarity_threshold=0.92, now=now,
        )
        assert not r_neg.hit

        # 4. Different numeric/batch identifier prevents false hit
        r_num = await lookup_cache(
            session, embedder, team_id=team_a.id, payload=payload, context_hash=ctx_a_v1,
            normalized_query="what is the refund policy for batch 2", similarity_threshold=0.92, now=now,
        )
        assert not r_num.hit

        # 5. Unrelated query misses
        r_unrel = await lookup_cache(
            session, embedder, team_id=team_a.id, payload=payload, context_hash=ctx_a_v1,
            normalized_query="describe how database sharding works", similarity_threshold=0.92, now=now,
        )
        assert not r_unrel.hit

        # 6. Cross-team isolation
        r_other = await lookup_cache(
            session, embedder, team_id=team_b.id, payload=payload, context_hash=ctx_b_v1,
            normalized_query="please explain the standard refund policy", similarity_threshold=0.92, now=now,
        )
        assert not r_other.hit

        # 7. Prompt version change misses
        r_v2 = await lookup_cache(
            session, embedder, team_id=team_a.id, payload=payload, context_hash=ctx_a_v2,
            normalized_query="explain the standard refund policy clearly", similarity_threshold=0.92, now=now,
        )
        assert not r_v2.hit

        # 8. Expired entry misses
        r_exp = await lookup_cache(
            session, embedder, team_id=team_a.id, payload=payload, context_hash=ctx_a_v1,
            normalized_query="explain the standard refund policy clearly", similarity_threshold=0.92,
            now=now + timedelta(seconds=120),
        )
        assert not r_exp.hit

        analytics = await get_cache_analytics(session, team_id=team_a.id)
        assert analytics["exact_hits"] == 1
        assert analytics["semantic_hits"] == 1
        assert analytics["saved_reference_micro_inr"] == 2400


@pytest.mark.asyncio
async def test_gateway_caches_eligible_request_and_bypasses_for_chaos(clients, monkeypatch):
    control, gateway, sessions = clients
    key, _ = await _create_team(control, sessions)
    provider = CountingProvider("groq")
    gateway_app.state.providers = FakeRegistry([provider])
    gateway_app.state.embedder = DeterministicFakeEmbedder({
        "explain how tomato gateway handles retries": [1.0, 0.0, 0.0, 0.0],
        "please explain how tomato gateway retries": [0.99, 0.12, 0.0, 0.0],
    })
    monkeypatch.setattr(
        gateway_routes,
        "get_settings",
        lambda: type("S", (), {"enable_eval_hooks": True, "api_key_pepper": "", "cache_enabled": True, "cache_similarity_threshold": 0.92, "cache_ttl_seconds": 3600})(),
    )

    # Miss -> calls provider and stores
    r1 = await gateway.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json={"messages": [{"role": "user", "content": "Explain how Tomato gateway handles retries"}]},
    )
    assert r1.status_code == 200
    assert provider.calls == 1

    # Similar query -> semantic hit (no second provider call!)
    r2 = await gateway.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json={"messages": [{"role": "user", "content": "Please explain how Tomato gateway retries"}]},
    )
    assert r2.status_code == 200
    assert r2.headers["X-Tomato-Cache"] == "semantic"
    assert r2.json()["choices"][0]["message"]["content"] == "answer-1"
    assert provider.calls == 1

    # Chaos request bypasses cache and hits healthy provider
    r3 = await gateway.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}", "X-Tomato-Chaos": "fail-provider=gemini"},
        json={"messages": [{"role": "user", "content": "Explain how Tomato gateway handles retries"}]},
    )
    assert r3.status_code == 200
    assert provider.calls == 2
    assert r3.json()["choices"][0]["message"]["content"] == "answer-2"
