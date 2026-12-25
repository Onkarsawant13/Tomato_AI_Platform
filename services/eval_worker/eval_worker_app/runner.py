"""Independent evaluation worker that runs prompt/model comparisons strictly via Tomato Gateway.

Security model (strict tenant isolation):
- When invoked by the background worker loop, each evaluation job mints an ephemeral
  API key strictly scoped to `evaluation.team_id`, executes all requests exclusively
  through the Tomato Gateway (preserving rate limits, budgets, guardrails, ledger,
  and traces under the owning team), and immediately revokes the key in a `finally:`
  block. Raw ephemeral keys are never logged, persisted, or returned.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import time
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tomato_shared.budgets import compute_reference_cost_micro_inr, extract_reported_usage, micro_inr_to_inr_str
from tomato_shared.db import SessionFactory
from tomato_shared.models import ApiKey, EvalCase, Evaluation, EvaluationResult
from tomato_shared.security import hash_api_key
from tomato_shared.settings import get_settings

logger = logging.getLogger(__name__)


def _score_output(output_text: str | None, expected: str) -> bool:
    """Deterministic case-insensitive normalized substring/exact accuracy check."""
    if not output_text:
        return False
    norm_out = " ".join(output_text.casefold().split())
    norm_exp = " ".join(expected.casefold().split())
    return norm_out == norm_exp or norm_exp in norm_out


def _model_reference_prices(model: str, settings: Any) -> tuple[float | None, float | None]:
    if model == settings.gemini_model or "gemini" in model.lower():
        return (
            settings.gemini_input_reference_price_per_million_usd,
            settings.gemini_output_reference_price_per_million_usd,
        )
    if model == settings.groq_model or "gpt-oss" in model.lower() or "groq" in model.lower():
        return (
            settings.groq_input_reference_price_per_million_usd,
            settings.groq_output_reference_price_per_million_usd,
        )
    return None, None


async def _mint_ephemeral_team_key(session: AsyncSession, team_id: uuid.UUID, pepper: str) -> tuple[str, ApiKey]:
    raw_key = f"tm_eval_{secrets.token_urlsafe(32)}"
    digest = hash_api_key(raw_key, pepper)
    key_row = ApiKey(team_id=team_id, key_hash=digest, key_prefix=raw_key[:16], revoked=False)
    session.add(key_row)
    await session.commit()
    return raw_key, key_row


async def _revoke_ephemeral_key(session: AsyncSession, key_row: ApiKey) -> None:
    try:
        key_row.revoked = True
        await session.commit()
    except Exception as exc:
        logger.warning("Failed to revoke ephemeral eval key %s: %s", key_row.key_prefix, exc.__class__.__name__)


async def run_evaluation(
    session: AsyncSession,
    evaluation_id: uuid.UUID,
    *,
    gateway_base_url: str,
    api_key: str | None = None,
    http_client: httpx.AsyncClient,
) -> Evaluation:
    """Execute one evaluation job strictly through Tomato's OpenAI-compatible gateway.

    If `api_key` is omitted (default for background worker), an ephemeral key strictly
    scoped to `evaluation.team_id` is created for the duration of the job and revoked
    immediately afterward.
    """
    settings = get_settings()
    evaluation = await session.get(Evaluation, evaluation_id)
    if evaluation is None:
        raise ValueError(f"Evaluation {evaluation_id} not found")

    cases = (
        await session.scalars(select(EvalCase).where(EvalCase.dataset_id == evaluation.dataset_id))
    ).all()
    targets = evaluation.prompt_versions or []
    models = evaluation.models or []

    evaluation.status = "running"
    evaluation.total_cases = len(cases) * len(targets) * len(models)
    evaluation.completed_cases = 0
    evaluation.error_message = None
    await session.commit()

    ephemeral_row: ApiKey | None = None
    active_key = api_key
    if not active_key:
        active_key, ephemeral_row = await _mint_ephemeral_team_key(
            session, evaluation.team_id, settings.api_key_pepper
        )

    url = f"{gateway_base_url.rstrip('/')}/v1/chat/completions"
    summary: dict[str, dict[str, Any]] = {}
    total_failures = 0
    last_failure_reason: str | None = None

    try:
        for target in targets:
            slug = str(target["prompt_slug"])
            ver = int(target["version"])
            for requested_model in models:
                bucket_key = f"{slug}@v{ver}::{requested_model}"
                latencies: list[float] = []
                passed_count = 0
                total_count = 0
                mismatch_count = 0
                failure_count = 0
                total_in = 0
                total_out = 0
                tokens_observed = False
                cost_micro_sum = 0
                cost_observed = False

                for case in cases:
                    total_count += 1
                    headers = {
                        "Authorization": f"Bearer {active_key}",
                        "X-Tomato-Cache": "bypass",
                        "X-Tomato-Prompt": slug,
                        "X-Tomato-Prompt-Version": str(ver),
                    }
                    body: dict[str, Any] = {
                        "model": requested_model,
                        "messages": [{"role": "user", "content": case.input_text}],
                        "stream": False,
                    }
                    if case.variables:
                        headers["X-Tomato-Prompt-Vars"] = json.dumps(case.variables, separators=(",", ":"))

                    started = time.perf_counter()
                    served_model: str | None = None
                    served_provider: str | None = None
                    output_text: str | None = None
                    in_tok: int | None = None
                    out_tok: int | None = None
                    ref_cost: int | None = None
                    err_text: str | None = None
                    passed = False
                    mismatch = False

                    try:
                        resp = await http_client.post(url, headers=headers, json=body, timeout=60.0)
                        latency_ms = (time.perf_counter() - started) * 1000.0
                        latencies.append(latency_ms)
                        if resp.status_code >= 400:
                            err_text = f"HTTP {resp.status_code}: {resp.text[:300]}"
                            failure_count += 1
                            total_failures += 1
                            last_failure_reason = err_text[:200]
                        else:
                            data = resp.json()
                            served_model = resp.headers.get("X-Tomato-Served-Model") or data.get("model")
                            served_provider = resp.headers.get("X-Tomato-Served-Provider")
                            # Do NOT misattribute a fallback model's output to the requested model.
                            if served_model and served_model != requested_model:
                                mismatch = True
                                mismatch_count += 1
                            output_text = ((data.get("choices") or [{}])[0].get("message") or {}).get("content")
                            in_tok, out_tok, _, _ = extract_reported_usage(data)
                            if in_tok is not None and out_tok is not None:
                                tokens_observed = True
                                total_in += in_tok
                                total_out += out_tok
                                in_p, out_p = _model_reference_prices(served_model or requested_model, settings)
                                ref_cost = compute_reference_cost_micro_inr(
                                    in_tok, out_tok, in_p, out_p, getattr(settings, "usd_to_inr_rate", Decimal("84.0"))
                                )
                                if ref_cost is not None:
                                    cost_observed = True
                                    cost_micro_sum += ref_cost
                            if not mismatch:
                                passed = _score_output(output_text, case.expected_output)
                                if passed:
                                    passed_count += 1
                    except Exception as exc:
                        latency_ms = (time.perf_counter() - started) * 1000.0
                        latencies.append(latency_ms)
                        err_text = str(exc)[:300]
                        failure_count += 1
                        total_failures += 1
                        last_failure_reason = err_text[:200]

                    session.add(
                        EvaluationResult(
                            evaluation_id=evaluation.id,
                            case_id=case.id,
                            prompt_slug=slug,
                            prompt_version=ver,
                            requested_model=requested_model,
                            served_model=served_model,
                            served_provider=served_provider,
                            attribution_mismatch=mismatch,
                            output_text=output_text,
                            expected_output=case.expected_output,
                            passed=passed,
                            latency_ms=latency_ms,
                            input_tokens=in_tok,
                            output_tokens=out_tok,
                            reference_cost_micro_inr=ref_cost,
                            error=err_text,
                        )
                    )
                    evaluation.completed_cases += 1
                    await session.commit()

                attributed_total = total_count - mismatch_count
                summary[bucket_key] = {
                    "prompt_slug": slug,
                    "prompt_version": ver,
                    "requested_model": requested_model,
                    "total_cases": total_count,
                    "attributed_cases": attributed_total,
                    "passed": passed_count,
                    "accuracy": (passed_count / attributed_total) if attributed_total > 0 else None,
                    "avg_latency_ms": (sum(latencies) / len(latencies)) if latencies else None,
                    "input_tokens": total_in if tokens_observed else None,
                    "output_tokens": total_out if tokens_observed else None,
                    "reference_cost_inr": micro_inr_to_inr_str(cost_micro_sum) if cost_observed else None,
                    "failures": failure_count,
                    "attribution_mismatches": mismatch_count,
                    "cost_basis": "reference",
                }

        evaluation.summary = summary
        if evaluation.total_cases > 0 and total_failures == evaluation.total_cases:
            evaluation.status = "failed"
            evaluation.error_message = f"{total_failures}/{evaluation.total_cases} cases failed (last: {last_failure_reason})"
        else:
            evaluation.status = "completed"
            if total_failures > 0:
                evaluation.error_message = f"{total_failures}/{evaluation.total_cases} cases failed (last: {last_failure_reason})"
        evaluation.completed_at = datetime.now(timezone.utc)
        await session.commit()
        logger.info(
            "Evaluation %s finished: status=%s completed=%d/%d failures=%d team=%s",
            evaluation.id,
            evaluation.status,
            evaluation.completed_cases,
            evaluation.total_cases,
            total_failures,
            evaluation.team_id,
        )
    except Exception as exc:
        evaluation.status = "failed"
        evaluation.error_message = str(exc)[:500]
        evaluation.completed_at = datetime.now(timezone.utc)
        await session.commit()
        logger.warning("Evaluation %s errored: %s", evaluation.id, exc.__class__.__name__)
    finally:
        if ephemeral_row is not None:
            await _revoke_ephemeral_key(session, ephemeral_row)
    return evaluation


async def worker_loop() -> None:
    gateway_url = os.getenv("GATEWAY_INTERNAL_URL", "http://gateway:8000")
    poll_seconds = float(os.getenv("EVAL_POLL_INTERVAL_SECONDS", "3.0"))
    logger.info("Eval worker started (gateway=%s, mode=team-scoped-ephemeral-keys)", gateway_url)
    async with httpx.AsyncClient() as client:
        while True:
            try:
                async with SessionFactory() as session:
                    queued = await session.scalar(
                        select(Evaluation)
                        .where(Evaluation.status == "queued")
                        .order_by(Evaluation.created_at.asc())
                        .limit(1)
                    )
                    if queued is not None:
                        await run_evaluation(
                            session,
                            queued.id,
                            gateway_base_url=gateway_url,
                            api_key=None,
                            http_client=client,
                        )
            except Exception as exc:
                logger.warning("Eval worker iteration error: %s", exc.__class__.__name__)
            await asyncio.sleep(poll_seconds)


if __name__ == "__main__":
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
    asyncio.run(worker_loop())
