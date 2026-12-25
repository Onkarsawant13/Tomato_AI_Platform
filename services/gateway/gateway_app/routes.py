import asyncio
import json
import random
import time
import uuid
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse, StreamingResponse
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from gateway_app.provider_registry import ProviderRegistry
from tomato_shared.budgets import (
    BudgetReservationHandle,
    compute_reference_cost_micro_inr,
    current_budget_period,
    estimate_input_tokens,
    extract_reported_usage,
    inr_to_micro_inr,
    persist_reservation,
    reconcile_reservation_and_ledger,
)
from tomato_shared.db import get_session
from tomato_shared.guardrails import find_blocked_topic, redact_chat_payload, redact_text
from tomato_shared.json_validation import (
    SchemaError,
    extract_response_format_schema,
    validate_json_output,
)
from tomato_shared.models import ApiKey, PolicyViolation, RoutingPolicy, Team
from tomato_shared.prompts import PromptError, render_template, resolve_prompt_version
from tomato_shared.providers.base import ChatProvider, ProviderError
from tomato_shared.schemas import ChatCompletionRequest
from tomato_shared.security import hash_api_key, secure_hash_matches
from tomato_shared.semantic_cache import (
    build_context_hash,
    check_cache_eligibility,
    lookup_cache,
    record_cache_metric,
    store_cache_entry,
)
from tomato_shared.settings import get_settings


def _emit_trace(request: Request, event: dict[str, Any]) -> None:
    publisher = getattr(request.app.state, "trace_publisher", None)
    if publisher is not None:
        publisher.enqueue(event)

router = APIRouter()


class APIError(Exception):
    def __init__(
        self,
        status_code: int,
        message: str,
        code: str,
        error_type: str = "gateway_error",
        headers: dict[str, str] | None = None,
    ):
        self.status_code = status_code
        self.message = message
        self.code = code
        self.error_type = error_type
        self.headers = headers or {}


def _error(
    status: int,
    message: str,
    code: str,
    error_type: str = "gateway_error",
    headers: dict[str, str] | None = None,
) -> APIError:
    return APIError(status, message, code, error_type=error_type, headers=headers)


async def api_error_handler(_: Request, exc: APIError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": {"message": exc.message, "type": exc.error_type, "code": exc.code}},
        headers=exc.headers or None,
    )


async def authenticate_team(
    request: Request,
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> Team:
    if not authorization or not authorization.startswith("Bearer "):
        raise _error(401, "A valid Bearer API key is required", "invalid_api_key")
    raw_key = authorization[7:].strip()
    if not raw_key or len(raw_key) > 256:
        raise _error(401, "A valid Bearer API key is required", "invalid_api_key")
    digest = hash_api_key(raw_key, get_settings().api_key_pepper)
    result = await session.execute(
        select(ApiKey).options(selectinload(ApiKey.team)).where(
            ApiKey.key_hash == digest,
            ApiKey.revoked.is_(False),
        )
    )
    api_key = result.scalar_one_or_none()
    if api_key is None or not secure_hash_matches(digest, api_key.key_hash):
        raise _error(401, "A valid Bearer API key is required", "invalid_api_key")
    if api_key.expires_at is not None:
        exp = api_key.expires_at if api_key.expires_at.tzinfo else api_key.expires_at.replace(tzinfo=timezone.utc)
        if exp <= datetime.now(timezone.utc):
            raise _error(401, "API key has expired", "api_key_expired")
    request.state.api_key_id = api_key.id
    return api_key.team


def _provider_order(
    registry: ProviderRegistry,
    candidates: list[ChatProvider],
    requested_model: str,
    policy: str,
    quality_scores: dict[str, float] | None = None,
    payload: dict[str, Any] | None = None,
    observed_latency: dict[str, float | None] | None = None,
) -> list[ChatProvider]:
    if payload is not None:
        candidates = [
            candidate
            for candidate in candidates
            if not callable(getattr(candidate, "supports_request", None))
            or candidate.supports_request(payload)
        ]
    exact = [candidate for candidate in candidates if candidate.model == requested_model]
    if policy == "cheapest":
        order_by_cost = getattr(registry, "order_by_configured_cost", None)
        ranked = order_by_cost(candidates, payload) if callable(order_by_cost) else list(candidates)
    elif policy == "fastest":
        order_by_latency = getattr(registry, "order_by_observed_latency", None)
        ranked = (
            order_by_latency(candidates, observed_latency)
            if callable(order_by_latency)
            else sorted(
                candidates,
                key=lambda provider: ({"gemini": 0, "groq": 1}.get(provider.name, 2), provider.name),
            )
        )
    elif policy == "best_quality":
        scores = quality_scores or {}
        ranked = sorted(candidates, key=lambda provider: (-scores.get(provider.name, 0.0), provider.name))
    else:
        ranked = sorted(candidates, key=lambda provider: provider.name)
    return exact + [candidate for candidate in ranked if candidate not in exact]


def _chaos_provider(header_value: str | None) -> str | None:
    prefix = "fail-provider="
    if header_value and header_value.startswith(prefix):
        name = header_value[len(prefix):].strip().lower()
        if name in {"gemini", "groq"}:
            return name
    return None


def _provider_error_response(error: ProviderError) -> APIError:
    status = error.status_code
    if status < 400 or status > 599:
        status = 502
    return _error(status, redact_text(str(error)), "provider_error", error_type="provider_error")


def _transient(error: ProviderError) -> bool:
    return error.status_code in {408, 429, 502, 503, 504} or error.status_code >= 500


def _provider_timeout(settings: Any, provider: ChatProvider) -> float:
    return getattr(
        settings,
        f"{provider.name}_provider_timeout_seconds",
        getattr(settings, "provider_timeout_seconds", 35.0),
    )


def _provider_prices(registry: ProviderRegistry, provider_name: str) -> tuple[float | None, float | None, str | None]:
    prices = getattr(registry, "prices", {})
    sources = getattr(registry, "reference_price_sources", {})
    in_p, out_p = prices.get(provider_name, (None, None))
    return in_p, out_p, sources.get(provider_name)


def _bound_output_tokens(payload: dict[str, Any], settings: Any) -> int:
    default_max = int(getattr(settings, "default_max_output_tokens", 1024))
    cap = int(getattr(settings, "max_output_tokens_cap", 4096))
    raw = payload.get("max_completion_tokens", payload.get("max_tokens"))
    if raw is None:
        bounded = min(default_max, cap)
        payload["max_completion_tokens"] = bounded
        return bounded
    bounded = max(1, min(int(raw), cap))
    if "max_completion_tokens" in payload:
        payload["max_completion_tokens"] = bounded
    else:
        payload["max_tokens"] = bounded
    return bounded


async def _record_violation(
    session: AsyncSession,
    *,
    request_id: str,
    team_id: uuid.UUID,
    violation_type: str,
    rule: str | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    if not hasattr(session, "add") or not hasattr(session, "commit"):
        return
    session.add(
        PolicyViolation(
            request_id=request_id,
            team_id=team_id,
            violation_type=violation_type,
            rule=rule,
            details=details or {},
        )
    )
    await session.commit()


async def _wait_before_retry(
    error: ProviderError,
    attempt: int,
    deadline: float,
    settings: Any,
) -> bool:
    if error.status_code == 429:
        return False
    remaining = deadline - asyncio.get_running_loop().time()
    if remaining <= 0:
        return False
    if error.retry_after_seconds is not None:
        delay = error.retry_after_seconds
    else:
        ceiling = min(
            getattr(settings, "retry_backoff_max_seconds", 0.0),
            getattr(settings, "retry_backoff_base_seconds", 0.0) * (2**attempt),
        )
        delay = random.uniform(0.0, max(0.0, ceiling))
    if delay >= remaining:
        return False
    await asyncio.sleep(delay)
    return True


async def _reserve_attempt(
    *,
    session: AsyncSession,
    limiter: Any,
    registry: ProviderRegistry,
    settings: Any,
    team: Team,
    request_id: str,
    period: str,
    provider: ChatProvider,
    payload: dict[str, Any],
    attempt_type: str,
    attempt_seq: int,
) -> BudgetReservationHandle | None:
    if limiter is None:
        return None
    in_est = estimate_input_tokens(payload)
    out_est = int(
        payload.get("max_completion_tokens", payload.get("max_tokens", getattr(settings, "default_max_output_tokens", 1024)))
    )
    in_price, out_price, _ = _provider_prices(registry, provider.name)
    fx = getattr(settings, "usd_to_inr_rate", Decimal("84.0"))
    est_micro_inr = compute_reference_cost_micro_inr(
        in_est, out_est, in_price, out_price, fx, round_up=True
    ) or 0
    budget_micro_inr = inr_to_micro_inr(team.budget_inr)
    token_budget = team.token_budget

    allowed, reason = await limiter.reserve(
        team_id=team.id,
        period=period,
        reserve_micro_inr=est_micro_inr,
        reserve_tokens=in_est + out_est,
        budget_micro_inr=budget_micro_inr,
        token_budget=token_budget,
    )
    if not allowed:
        await _record_violation(
            session,
            request_id=request_id,
            team_id=team.id,
            violation_type="budget_exceeded",
            rule=reason,
            details={"period": period, "attempt_type": attempt_type, "provider": provider.name},
        )
        raise _error(
            429,
            f"Team budget exceeded ({reason.replace('_', ' ')})",
            "insufficient_quota",
            error_type="insufficient_quota",
        )

    handle = BudgetReservationHandle(
        idempotency_key=f"{request_id}:{attempt_type}:{attempt_seq}:{provider.name}",
        request_id=request_id,
        team_id=team.id,
        budget_period=period,
        reserved_input_tokens=in_est,
        reserved_output_tokens=out_est,
        reserved_micro_inr=est_micro_inr,
        provider=provider.name,
        model=provider.model,
        attempt_type=attempt_type,
    )
    if hasattr(session, "add") and hasattr(session, "commit"):
        await persist_reservation(session, handle)
    return handle


async def _finalize_attempt(
    *,
    session: AsyncSession,
    limiter: Any,
    registry: ProviderRegistry,
    settings: Any,
    handle: BudgetReservationHandle | None,
    api_key_id: uuid.UUID | None,
    usage_status: str,
    response_obj: dict[str, Any] | None = None,
) -> None:
    if handle is None or limiter is None:
        return
    in_price, out_price, price_source = _provider_prices(registry, handle.provider)
    price_as_of = getattr(settings, "reference_price_as_of", "2026-12-25")
    fx = getattr(settings, "usd_to_inr_rate", Decimal("84.0"))

    in_tok: int | None = None
    out_tok: int | None = None
    total_tok: int | None = None
    usage_details: dict[str, Any] = {}
    ref_micro_inr: int | None = None
    cost_basis = "none" if usage_status == "failed_no_charge" else "unknown"

    if usage_status == "reported":
        in_tok, out_tok, total_tok, usage_details = extract_reported_usage(response_obj)
        if in_tok is None or out_tok is None:
            usage_status = "missing"
            cost_basis = "unknown"
        else:
            ref_micro_inr = compute_reference_cost_micro_inr(
                in_tok, out_tok, in_price, out_price, fx, round_up=False
            )
            cost_basis = "reference" if ref_micro_inr is not None else "unknown"

    if hasattr(session, "add") and hasattr(session, "commit"):
        await reconcile_reservation_and_ledger(
            session,
            limiter,
            handle,
            api_key_id=api_key_id,
            usage_status=usage_status,
            input_tokens=in_tok,
            output_tokens=out_tok,
            total_tokens=total_tok,
            usage_details=usage_details,
            reference_cost_micro_inr=ref_micro_inr,
            cost_basis=cost_basis,
            price_source=price_source,
            price_as_of=price_as_of if price_source else None,
        )
    else:
        reserved_tokens = handle.reserved_input_tokens + handle.reserved_output_tokens
        mode = (
            "reconcile"
            if usage_status == "reported"
            else ("release" if usage_status == "failed_no_charge" else "hold")
        )
        await limiter.finalize(
            team_id=handle.team_id,
            period=handle.budget_period,
            mode=mode,
            reserved_micro_inr=handle.reserved_micro_inr,
            reserved_tokens=reserved_tokens,
            actual_micro_inr=ref_micro_inr or 0,
            actual_tokens=total_tok or 0,
        )


def _is_non_billable_error(error: ProviderError) -> bool:
    return error.status_code in {400, 401, 403, 404, 422, 429}


async def _provider_completion(
    request: Request,
    session: AsyncSession,
    team: Team,
    api_key_id: uuid.UUID | None,
    request_id: str,
    period: str,
    providers: list[ChatProvider],
    payload: dict[str, Any],
    settings: Any,
    deadline: float,
    attempt_type_override: str | None = None,
) -> tuple[dict[str, Any], ChatProvider]:
    resilience = request.app.state.resilience
    limiter = getattr(request.app.state, "budget_limiter", None)
    registry = request.app.state.providers
    last_error: ProviderError | None = None
    loop = asyncio.get_running_loop()
    attempt_seq = 0
    for provider_index, provider in enumerate(providers):
        if deadline - loop.time() <= 0:
            last_error = ProviderError("gateway", "Request deadline exceeded", 504)
            break
        if provider_index:
            await resilience.record_fallback(providers[provider_index - 1].name)
        for attempt in range(getattr(settings, "provider_max_retries", 0) + 1):
            admitted, state = await resilience.acquire(provider.name)
            if not admitted:
                last_error = ProviderError(
                    provider.name,
                    f"{provider.name} circuit breaker is {state.lower()}",
                    503,
                )
                break
            remaining = deadline - loop.time()
            if remaining <= 0:
                last_error = ProviderError("gateway", "Request deadline exceeded", 504)
                break

            attempt_seq += 1
            if attempt_type_override:
                attempt_type = attempt_type_override
            elif provider_index > 0:
                attempt_type = "fallback"
            elif attempt > 0:
                attempt_type = "retry"
            else:
                attempt_type = "primary"

            handle = await _reserve_attempt(
                session=session,
                limiter=limiter,
                registry=registry,
                settings=settings,
                team=team,
                request_id=request_id,
                period=period,
                provider=provider,
                payload=payload,
                attempt_type=attempt_type,
                attempt_seq=attempt_seq,
            )

            started = loop.time()
            try:
                async with asyncio.timeout(
                    min(_provider_timeout(settings, provider), remaining)
                ):
                    completion = await provider.complete(payload)
            except TimeoutError:
                error = ProviderError(provider.name, f"{provider.name} request timed out", 504)
                await _finalize_attempt(
                    session=session,
                    limiter=limiter,
                    registry=registry,
                    settings=settings,
                    handle=handle,
                    api_key_id=api_key_id,
                    usage_status="missing",
                )
            except ProviderError as exc:
                error = exc
                status = "failed_no_charge" if _is_non_billable_error(exc) else "missing"
                await _finalize_attempt(
                    session=session,
                    limiter=limiter,
                    registry=registry,
                    settings=settings,
                    handle=handle,
                    api_key_id=api_key_id,
                    usage_status=status,
                )
            except BaseException:
                await _finalize_attempt(
                    session=session,
                    limiter=limiter,
                    registry=registry,
                    settings=settings,
                    handle=handle,
                    api_key_id=api_key_id,
                    usage_status="missing",
                )
                raise
            else:
                elapsed = loop.time() - started
                await resilience.record_success(provider.name, elapsed * 1000)
                await _finalize_attempt(
                    session=session,
                    limiter=limiter,
                    registry=registry,
                    settings=settings,
                    handle=handle,
                    api_key_id=api_key_id,
                    usage_status="reported",
                    response_obj=completion,
                )
                if loop.time() >= deadline:
                    raise _provider_error_response(
                        ProviderError("gateway", "Request deadline exceeded", 504)
                    )
                return completion, provider

            last_error = error
            if error.status_code != 400:
                await resilience.record_failure(provider.name, (loop.time() - started) * 1000)
            if (
                not _transient(error)
                or attempt >= getattr(settings, "provider_max_retries", 0)
                or not await _wait_before_retry(error, attempt, deadline, settings)
            ):
                break
    if deadline <= loop.time():
        raise _provider_error_response(
            ProviderError("gateway", "Request deadline exceeded", 504)
        )
    if last_error is not None:
        raise _provider_error_response(last_error)
    raise _error(503, "No healthy provider is available", "provider_unavailable")


async def _provider_stream_start(
    request: Request,
    session: AsyncSession,
    team: Team,
    api_key_id: uuid.UUID | None,
    request_id: str,
    period: str,
    providers: list[ChatProvider],
    payload: dict[str, Any],
    settings: Any,
    deadline: float,
) -> tuple[ChatProvider, AsyncIterator[dict[str, Any]], dict[str, Any], BudgetReservationHandle | None]:
    resilience = request.app.state.resilience
    limiter = getattr(request.app.state, "budget_limiter", None)
    registry = request.app.state.providers
    last_error: ProviderError | None = None
    loop = asyncio.get_running_loop()
    attempt_seq = 0
    for provider_index, provider in enumerate(providers):
        if deadline - loop.time() <= 0:
            last_error = ProviderError("gateway", "Request deadline exceeded", 504)
            break
        if provider_index:
            await resilience.record_fallback(providers[provider_index - 1].name)
        for attempt in range(getattr(settings, "provider_max_retries", 0) + 1):
            admitted, state = await resilience.acquire(provider.name)
            if not admitted:
                last_error = ProviderError(
                    provider.name,
                    f"{provider.name} circuit breaker is {state.lower()}",
                    503,
                )
                break
            remaining = deadline - loop.time()
            if remaining <= 0:
                last_error = ProviderError("gateway", "Request deadline exceeded", 504)
                break

            attempt_seq += 1
            attempt_type = "fallback" if provider_index > 0 else ("retry" if attempt > 0 else "primary")
            handle = await _reserve_attempt(
                session=session,
                limiter=limiter,
                registry=registry,
                settings=settings,
                team=team,
                request_id=request_id,
                period=period,
                provider=provider,
                payload=payload,
                attempt_type=attempt_type,
                attempt_seq=attempt_seq,
            )

            stream = provider.stream(payload)
            started = loop.time()
            attempt_error: ProviderError | None = None
            keep_stream = False
            try:
                async with asyncio.timeout(
                    min(_provider_timeout(settings, provider), remaining)
                ):
                    first_chunk = await anext(stream)
            except StopAsyncIteration:
                attempt_error = ProviderError(provider.name, "Provider returned an empty stream", 502)
            except TimeoutError:
                attempt_error = ProviderError(provider.name, f"{provider.name} stream timed out", 504)
            except ProviderError as exc:
                attempt_error = exc
            else:
                elapsed = loop.time() - started
                if loop.time() >= deadline:
                    attempt_error = ProviderError("gateway", "Request deadline exceeded", 504)
                else:
                    await resilience.record_success(provider.name, elapsed * 1000)
                    if loop.time() >= deadline:
                        attempt_error = ProviderError(
                            "gateway", "Request deadline exceeded", 504
                        )
                    else:
                        keep_stream = True
                        return provider, stream, first_chunk, handle
            finally:
                if not keep_stream:
                    await stream.aclose()

            if handle is not None and attempt_error is not None:
                status = "failed_no_charge" if _is_non_billable_error(attempt_error) else "missing"
                await _finalize_attempt(
                    session=session,
                    limiter=limiter,
                    registry=registry,
                    settings=settings,
                    handle=handle,
                    api_key_id=api_key_id,
                    usage_status=status,
                )

            last_error = attempt_error
            if last_error is not None and last_error.status_code != 400:
                await resilience.record_failure(
                    provider.name, (loop.time() - started) * 1000
                )
            if (
                last_error is None
                or not _transient(last_error)
                or attempt >= getattr(settings, "provider_max_retries", 0)
                or not await _wait_before_retry(last_error, attempt, deadline, settings)
            ):
                break
    if deadline <= loop.time():
        raise _provider_error_response(
            ProviderError("gateway", "Request deadline exceeded", 504)
        )
    if last_error is not None:
        raise _provider_error_response(last_error)
    raise _error(503, "No healthy provider could start a stream", "provider_unavailable")


async def _validate_or_repair_completion(
    *,
    request: Request,
    session: AsyncSession,
    team: Team,
    api_key_id: uuid.UUID | None,
    request_id: str,
    period: str,
    providers: list[ChatProvider],
    payload: dict[str, Any],
    settings: Any,
    deadline: float,
    completion: dict[str, Any],
    mode: str,
    schema: dict[str, Any] | None,
) -> dict[str, Any]:
    choices = completion.get("choices") or []
    message = (choices[0].get("message") or {}) if choices else {}
    content = message.get("content")
    valid, normalized, err = validate_json_output(content, mode, schema)
    if valid:
        updated = dict(completion)
        updated_choices = [dict(choices[0])]
        updated_msg = dict(message)
        updated_msg["content"] = normalized
        updated_choices[0]["message"] = updated_msg
        updated["choices"] = updated_choices
        return updated

    # Perform at most ONE automatic repair round, accounted separately as schema_repair.
    repair_messages = list(payload.get("messages", []))
    repair_messages.append({"role": "assistant", "content": content or ""})
    repair_instruction = (
        f"Your previous output failed validation: {err} "
        "Respond strictly with valid JSON only, with no markdown fences or extra text."
    )
    if schema is not None:
        repair_instruction += f" Conform to schema: {json.dumps(schema, separators=(',', ':'))}"
    repair_messages.append({"role": "user", "content": repair_instruction})
    repair_payload = dict(payload)
    repair_payload["messages"] = repair_messages
    repair_payload["stream"] = False

    repaired, _ = await _provider_completion(
        request,
        session,
        team,
        api_key_id,
        request_id,
        period,
        providers,
        repair_payload,
        settings,
        deadline,
        attempt_type_override="schema_repair",
    )
    r_choices = repaired.get("choices") or []
    r_message = (r_choices[0].get("message") or {}) if r_choices else {}
    r_valid, r_normalized, r_err = validate_json_output(r_message.get("content"), mode, schema)
    if not r_valid:
        await _record_violation(
            session,
            request_id=request_id,
            team_id=team.id,
            violation_type="schema_invalid",
            rule=mode,
            details={"reason": redact_text(r_err or "validation_failed")[:240]},
        )
        raise _error(
            502,
            f"Provider output failed JSON schema validation after repair: {r_err}",
            "schema_validation_failed",
        )
    updated = dict(repaired)
    updated_choices = [dict(r_choices[0])]
    updated_msg = dict(r_message)
    updated_msg["content"] = r_normalized
    updated_choices[0]["message"] = updated_msg
    updated["choices"] = updated_choices
    return updated


@router.post("/v1/chat/completions")
async def chat_completions(
    body: ChatCompletionRequest,
    request: Request,
    team: Team = Depends(authenticate_team),
    session: AsyncSession = Depends(get_session),
    x_tomato_chaos: str | None = Header(default=None, alias="X-Tomato-Chaos"),
    x_tomato_route: str | None = Header(default=None, alias="X-Tomato-Route"),
    x_tomato_cache: str | None = Header(default=None, alias="X-Tomato-Cache"),
    x_tomato_prompt: str | None = Header(default=None, alias="X-Tomato-Prompt"),
    x_tomato_prompt_version: str | None = Header(default=None, alias="X-Tomato-Prompt-Version"),
    x_tomato_prompt_vars: str | None = Header(default=None, alias="X-Tomato-Prompt-Vars"),
) -> Any:
    settings = get_settings()
    req_started = time.perf_counter()
    request_id = f"req_{uuid.uuid4().hex}"
    api_key_id = getattr(request.state, "api_key_id", None)
    deadline = asyncio.get_running_loop().time() + getattr(
        settings, "request_deadline_seconds", 90.0
    )
    period = current_budget_period(mode=getattr(settings, "budget_period", "monthly"))
    selected_route = x_tomato_route if x_tomato_route and len(x_tomato_route) <= 120 else "default"
    trace_event: dict[str, Any] = {
        "request_id": request_id,
        "team_id": str(team.id),
        "route": selected_route,
        "policy": "cheapest",
        "requested_model": body.model,
        "provider": None,
        "model": None,
        "attempts": [],
        "retry_count": 0,
        "fallback_used": False,
        "input_tokens": None,
        "output_tokens": None,
        "total_tokens": None,
        "reference_cost_micro_inr": None,
        "actual_billed_cost_micro_inr": None,
        "total_latency_ms": 0.0,
        "ttft_ms": None,
        "gateway_overhead_ms": None,
        "cache_hit": False,
        "cache_match_type": None,
        "guardrail_decisions": {},
        "prompt_version": x_tomato_prompt_version,
        "status_code": 500,
        "status": "error",
        "error_code": None,
        "error_message": None,
    }

    payload = body.provider_payload()
    resolved_prompt_ref: str | None = x_tomato_prompt_version

    # 0. Optional Prompt Registry resolution (before guardrails so rendered content is checked!).
    if x_tomato_prompt and hasattr(session, "scalar"):
        pinned_ver: int | None = None
        if x_tomato_prompt_version:
            try:
                pinned_ver = int(x_tomato_prompt_version.lstrip("v"))
            except ValueError as exc:
                raise _error(400, "X-Tomato-Prompt-Version must be a positive integer", "invalid_prompt_version") from exc
        prompt_vars: dict[str, Any] = {}
        if x_tomato_prompt_vars:
            try:
                parsed_vars = json.loads(x_tomato_prompt_vars)
                if not isinstance(parsed_vars, dict):
                    raise ValueError("must be a JSON object")
                prompt_vars = parsed_vars
            except ValueError as exc:
                raise _error(400, "X-Tomato-Prompt-Vars must be a valid JSON object", "invalid_prompt_vars") from exc
        try:
            prompt_obj, prompt_ver_obj = await resolve_prompt_version(
                session, team_id=team.id, slug=x_tomato_prompt.strip(), version_number=pinned_ver
            )
            rendered_system = render_template(
                prompt_ver_obj.system_template, prompt_vars, prompt_ver_obj.variables
            )
            resolved_prompt_ref = f"{prompt_obj.slug}@v{prompt_ver_obj.version}"
            messages = list(payload.get("messages", []))
            messages.insert(0, {"role": "system", "content": rendered_system})
            if prompt_ver_obj.user_template:
                rendered_user = render_template(
                    prompt_ver_obj.user_template, prompt_vars, prompt_ver_obj.variables
                )
                messages.append({"role": "user", "content": rendered_user})
            payload["messages"] = messages
        except PromptError as exc:
            raise _error(exc.status_code, str(exc), "prompt_error", error_type="invalid_request_error") from exc

    # 1. Validate client-provided JSON schema (never resolve remote refs).
    try:
        schema_mode, schema_obj = extract_response_format_schema(payload.get("response_format"))
    except SchemaError as exc:
        raise _error(400, str(exc), exc.code, error_type="invalid_request_error") from exc

    # 2. Enforce atomic per-key RPM rate limit (counted once per client request, not per retry).
    limiter = getattr(request.app.state, "budget_limiter", None)
    if limiter is not None and api_key_id is not None:
        try:
            rl = await limiter.check_rpm(api_key_id, team.rpm_limit)
        except RedisError as exc:
            raise _error(
                503,
                "Distributed rate limiting is unavailable",
                "rate_limit_unavailable",
            ) from exc
        if not rl.allowed:
            await _record_violation(
                session,
                request_id=request_id,
                team_id=team.id,
                violation_type="rpm_exceeded",
                rule=f"rpm_limit={team.rpm_limit}",
            )
            trace_event.update({
                "status_code": 429,
                "status": "rate_limited",
                "error_code": "rate_limit_exceeded",
                "total_latency_ms": (time.perf_counter() - req_started) * 1000.0,
                "guardrail_decisions": {"rpm_blocked": True},
            })
            _emit_trace(request, trace_event)
            raise _error(
                429,
                "Rate limit exceeded for API key",
                "rate_limit_exceeded",
                error_type="rate_limit_error",
                headers={"Retry-After": str(rl.retry_after_seconds)},
            )

    # 3. Guardrails: blocked topics BEFORE any cache lookup or provider call.
    matched_topic = find_blocked_topic(payload.get("messages", []), team.blocked_topics)
    if matched_topic is not None:
        await _record_violation(
            session,
            request_id=request_id,
            team_id=team.id,
            violation_type="blocked_topic",
            rule=matched_topic[:120],
        )
        trace_event.update({
            "status_code": 400,
            "status": "blocked",
            "error_code": "content_policy_violation",
            "total_latency_ms": (time.perf_counter() - req_started) * 1000.0,
            "guardrail_decisions": {"blocked_topic": matched_topic[:120]},
        })
        _emit_trace(request, trace_event)
        raise _error(
            400,
            "Request blocked by team content policy",
            "content_policy_violation",
            error_type="invalid_request_error",
        )

    # 4. Guardrails: redact PII from message content and tool payloads before provider calls/traces.
    payload, redaction_stats = redact_chat_payload(payload)
    if redaction_stats.total > 0:
        trace_event["guardrail_decisions"]["pii_redacted"] = redaction_stats.as_dict()
        await _record_violation(
            session,
            request_id=request_id,
            team_id=team.id,
            violation_type="pii_redacted",
            rule="pii_redaction",
            details=redaction_stats.as_dict(),
        )

    # 5. Enforce bounded max output tokens before reserving budget.
    _bound_output_tokens(payload, settings)

    # 6. Hydrate team budget counters from durable PostgreSQL records if Redis key is cold.
    if limiter is not None:
        try:
            await limiter.ensure_hydrated(session, team.id, period)
        except RedisError as exc:
            raise _error(
                503,
                "Distributed budget coordination is unavailable",
                "budget_unavailable",
            ) from exc

    # 7. Resolve provider health, chaos exclusions, and team routing policy.
    registry: ProviderRegistry = request.app.state.providers
    candidates = registry.configured()
    resilience = request.app.state.resilience
    try:
        provider_health = await resilience.snapshot([provider.name for provider in candidates])
    except RedisError as exc:
        raise _error(
            503,
            "Shared provider resilience state is unavailable",
            "resilience_unavailable",
        ) from exc
    candidates = [
        provider
        for provider in candidates
        if provider_health.get(provider.name, {}).get("circuit_state") != "OPEN"
    ]
    chaos_provider = _chaos_provider(x_tomato_chaos) if settings.enable_eval_hooks else None
    if chaos_provider:
        candidates = [provider for provider in candidates if provider.name != chaos_provider]

    selected_route = x_tomato_route if x_tomato_route and len(x_tomato_route) <= 120 else "default"
    policy_result = await session.execute(
        select(RoutingPolicy).where(
            RoutingPolicy.team_id == team.id,
            RoutingPolicy.route == selected_route,
        )
    )
    policy = policy_result.scalar_one_or_none()
    if policy is None and selected_route != "default":
        policy_result = await session.execute(
            select(RoutingPolicy).where(
                RoutingPolicy.team_id == team.id,
                RoutingPolicy.route == "default",
            )
        )
        policy = policy_result.scalar_one_or_none()
    strategy = policy.strategy if policy else "cheapest"

    # 7b. Exact + semantic cache lookup (after auth, RPM, and guardrails).
    cache_enabled = bool(getattr(settings, "cache_enabled", True))
    cache_bypass_header = (x_tomato_cache or "").strip().lower() in {"bypass", "no-cache", "off"}
    eligible_for_cache, normalized_query, cache_reason = check_cache_eligibility(
        payload,
        chaos_active=bool(chaos_provider),
        disable_cache=(not cache_enabled) or cache_bypass_header,
    )
    context_hash = ""
    embedder = getattr(request.app.state, "embedder", None)
    if hasattr(session, "scalar"):
        if eligible_for_cache and normalized_query is not None:
            context_hash = build_context_hash(
                team_id=team.id,
                payload=payload,
                route=selected_route,
                strategy=strategy,
                requested_model=body.model,
                guardrail_policy_version=getattr(team, "guardrail_policy_version", 1),
                prompt_version=resolved_prompt_ref,
            )
            cache_hit = await lookup_cache(
                session,
                embedder,
                team_id=team.id,
                payload=payload,
                context_hash=context_hash,
                normalized_query=normalized_query,
                similarity_threshold=float(getattr(settings, "cache_similarity_threshold", 0.92)),
            )
            if cache_hit.hit and cache_hit.response is not None:
                total_ms = (time.perf_counter() - req_started) * 1000.0
                trace_event.update({
                    "policy": strategy,
                    "prompt_version": resolved_prompt_ref,
                    "cache_hit": True,
                    "cache_match_type": cache_hit.match_type,
                    "status_code": 200,
                    "status": "cache_hit",
                    "total_latency_ms": total_ms,
                    "gateway_overhead_ms": total_ms,
                    "reference_cost_micro_inr": 0,
                })
                _emit_trace(request, trace_event)
                return JSONResponse(
                    status_code=200,
                    content=cache_hit.response,
                    headers={
                        "X-Tomato-Cache": cache_hit.match_type,
                        "X-Tomato-Request-Id": request_id,
                    },
                )
        elif chaos_provider or cache_bypass_header:
            await record_cache_metric(
                session,
                team_id=team.id,
                match_type="bypass",
                latency_ms=0.0,
                reason=cache_reason,
            )

    ordered = _provider_order(
        registry,
        candidates,
        body.model,
        strategy,
        policy.quality_scores if policy else None,
        payload,
        {name: values.get("observed_latency_ms") for name, values in provider_health.items()},
    )
    if not ordered:
        raise _error(503, "No configured healthy provider is available", "provider_unavailable")

    try:
        # Schema-constrained streaming buffers and validates before emitting;
        # ordinary streaming remains genuinely incremental.
        if body.stream and schema_mode is not None:
            return await _buffered_schema_stream(
                request,
                session,
                team,
                api_key_id,
                request_id,
                period,
                ordered,
                payload,
                settings,
                deadline,
                schema_mode,
                schema_obj,
            )
        if body.stream:
            return await _stream_completion(
                request,
                session,
                team,
                api_key_id,
                request_id,
                period,
                ordered,
                payload,
                settings,
                deadline,
                trace_event=trace_event,
                req_started=req_started,
                strategy=strategy,
                prompt_version=resolved_prompt_ref,
            )
        provider_started = time.perf_counter()
        completion, selected_provider = await _provider_completion(
            request, session, team, api_key_id, request_id, period, ordered, payload, settings, deadline
        )
        provider_ms = (time.perf_counter() - provider_started) * 1000.0
        if schema_mode is not None:
            completion = await _validate_or_repair_completion(
                request=request,
                session=session,
                team=team,
                api_key_id=api_key_id,
                request_id=request_id,
                period=period,
                providers=ordered,
                payload=payload,
                settings=settings,
                deadline=deadline,
                completion=completion,
                mode=schema_mode,
                schema=schema_obj,
            )
        in_tok, out_tok, total_tok, _ = extract_reported_usage(completion)
        in_p, out_p, _ = _provider_prices(registry, selected_provider.name)
        fx = getattr(settings, "usd_to_inr_rate", Decimal("84.0"))
        ref_micro = (
            compute_reference_cost_micro_inr(in_tok, out_tok, in_p, out_p, fx)
            if (in_tok is not None and out_tok is not None)
            else None
        )
        if eligible_for_cache and normalized_query is not None and context_hash and hasattr(session, "add"):
            await store_cache_entry(
                session,
                embedder,
                team_id=team.id,
                context_hash=context_hash,
                normalized_query=normalized_query,
                response_payload=completion,
                provider=selected_provider.name,
                model=selected_provider.model,
                prompt_version=resolved_prompt_ref,
                reference_cost_micro_inr=ref_micro,
                ttl_seconds=int(getattr(settings, "cache_ttl_seconds", 3600)),
            )
        total_ms = (time.perf_counter() - req_started) * 1000.0
        served_model = completion.get("model") or selected_provider.model
        trace_event.update({
            "policy": strategy,
            "prompt_version": resolved_prompt_ref,
            "provider": selected_provider.name,
            "model": served_model,
            "fallback_used": ordered[0].name != selected_provider.name,
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "total_tokens": total_tok,
            "reference_cost_micro_inr": ref_micro,
            "total_latency_ms": total_ms,
            "gateway_overhead_ms": max(0.0, total_ms - provider_ms),
            "status_code": 200,
            "status": "ok",
        })
        _emit_trace(request, trace_event)
        resp_headers = {
            "X-Tomato-Request-Id": request_id,
            "X-Tomato-Served-Provider": selected_provider.name,
            "X-Tomato-Served-Model": served_model,
        }
        if resolved_prompt_ref:
            resp_headers["X-Tomato-Prompt-Version"] = resolved_prompt_ref
        return JSONResponse(status_code=200, content=completion, headers=resp_headers)
    except APIError as exc:
        trace_event.update({
            "policy": strategy,
            "prompt_version": resolved_prompt_ref,
            "status_code": exc.status_code,
            "status": "rate_limited" if exc.status_code == 429 else "error",
            "error_code": exc.code,
            "error_message": exc.message,
            "total_latency_ms": (time.perf_counter() - req_started) * 1000.0,
        })
        _emit_trace(request, trace_event)
        raise
    except RedisError as exc:
        raise _error(
            503,
            "Shared provider resilience state is unavailable",
            "resilience_unavailable",
        ) from exc


async def _buffered_schema_stream(
    request: Request,
    session: AsyncSession,
    team: Team,
    api_key_id: uuid.UUID | None,
    request_id: str,
    period: str,
    providers: list[ChatProvider],
    payload: dict[str, Any],
    settings: Any,
    deadline: float,
    schema_mode: str,
    schema_obj: dict[str, Any] | None,
) -> StreamingResponse:
    """Buffer a schema-constrained request, validate (+ up to 1 repair), then emit SSE."""
    non_stream_payload = dict(payload)
    non_stream_payload["stream"] = False
    completion, selected = await _provider_completion(
        request,
        session,
        team,
        api_key_id,
        request_id,
        period,
        providers,
        non_stream_payload,
        settings,
        deadline,
    )
    validated = await _validate_or_repair_completion(
        request=request,
        session=session,
        team=team,
        api_key_id=api_key_id,
        request_id=request_id,
        period=period,
        providers=providers,
        payload=non_stream_payload,
        settings=settings,
        deadline=deadline,
        completion=completion,
        mode=schema_mode,
        schema=schema_obj,
    )
    content = ((validated.get("choices") or [{}])[0].get("message") or {}).get("content", "")
    response_id = validated.get("id", f"chatcmpl-{uuid.uuid4().hex}")
    created = validated.get("created", int(time.time()))
    model = validated.get("model", selected.model)

    async def validated_events() -> AsyncIterator[str]:
        yield _sse_chunk(
            {"choices": [{"index": 0, "delta": {"role": "assistant", "content": content}, "finish_reason": None}]},
            response_id,
            created,
            model,
        )
        final_chunk: dict[str, Any] = {
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]
        }
        if validated.get("usage"):
            final_chunk["usage"] = validated["usage"]
        yield _sse_chunk(final_chunk, response_id, created, model)
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        validated_events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


async def _stream_completion(
    request: Request,
    session: AsyncSession,
    team: Team,
    api_key_id: uuid.UUID | None,
    request_id: str,
    period: str,
    providers: list[ChatProvider],
    payload: dict[str, Any],
    settings: Any,
    deadline: float,
    trace_event: dict[str, Any] | None = None,
    req_started: float | None = None,
    strategy: str = "cheapest",
    prompt_version: str | None = None,
) -> StreamingResponse:
    stream_start_perf = time.perf_counter()
    selected, selected_stream, first_chunk, handle = await _provider_stream_start(
        request, session, team, api_key_id, request_id, period, providers, payload, settings, deadline
    )
    ttft_ms = (time.perf_counter() - (req_started or stream_start_perf)) * 1000.0
    overhead_ms = max(0.0, (stream_start_perf - (req_started or stream_start_perf)) * 1000.0)

    response_id = first_chunk.get("id", f"chatcmpl-{uuid.uuid4().hex}")
    created = first_chunk.get("created", int(time.time()))
    model = first_chunk.get("model", selected.model)

    async def events() -> AsyncIterator[str]:
        stream_usage: dict[str, Any] | None = (
            first_chunk.get("usage") if isinstance(first_chunk.get("usage"), dict) else None
        )
        completed = False
        err_code: str | None = None
        err_msg: str | None = None
        try:
            yield _sse_chunk(first_chunk, response_id, created, model)
            while True:
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise ProviderError("gateway", "Request deadline exceeded", 504)
                try:
                    async with asyncio.timeout(
                        min(_provider_timeout(settings, selected), remaining)
                    ):
                        chunk = await anext(selected_stream)
                except StopAsyncIteration:
                    completed = True
                    break
                except TimeoutError as exc:
                    raise ProviderError(
                        selected.name, f"{selected.name} stream timed out", 504
                    ) from exc
                if isinstance(chunk.get("usage"), dict):
                    stream_usage = chunk["usage"]
                yield _sse_chunk(chunk, response_id, created, model)
        except ProviderError as exc:
            err_code = "stream_failed"
            err_msg = redact_text(str(exc))
            await request.app.state.resilience.record_failure(selected.name)
            error = {"error": {"message": err_msg, "type": "provider_error", "code": "stream_failed"}}
            yield f"data: {json.dumps(error, separators=(',', ':'))}\n\n"
            return
        finally:
            await selected_stream.aclose()
            limiter = getattr(request.app.state, "budget_limiter", None)
            registry = request.app.state.providers
            in_tok, out_tok, total_tok, _ = extract_reported_usage(
                {"usage": stream_usage} if stream_usage is not None else None
            )
            if completed and stream_usage is not None:
                await _finalize_attempt(
                    session=session,
                    limiter=limiter,
                    registry=registry,
                    settings=settings,
                    handle=handle,
                    api_key_id=api_key_id,
                    usage_status="reported",
                    response_obj={"usage": stream_usage},
                )
            else:
                await _finalize_attempt(
                    session=session,
                    limiter=limiter,
                    registry=registry,
                    settings=settings,
                    handle=handle,
                    api_key_id=api_key_id,
                    usage_status="missing",
                )
            if trace_event is not None:
                in_p, out_p, _ = _provider_prices(registry, selected.name)
                fx = getattr(settings, "usd_to_inr_rate", Decimal("84.0"))
                ref_micro = (
                    compute_reference_cost_micro_inr(in_tok, out_tok, in_p, out_p, fx)
                    if (in_tok is not None and out_tok is not None)
                    else None
                )
                trace_event.update({
                    "policy": strategy,
                    "prompt_version": prompt_version,
                    "provider": selected.name,
                    "model": model,
                    "fallback_used": providers[0].name != selected.name,
                    "input_tokens": in_tok,
                    "output_tokens": out_tok,
                    "total_tokens": total_tok,
                    "reference_cost_micro_inr": ref_micro,
                    "ttft_ms": ttft_ms,
                    "gateway_overhead_ms": overhead_ms,
                    "total_latency_ms": (time.perf_counter() - (req_started or stream_start_perf)) * 1000.0,
                    "status_code": 200 if completed else 502,
                    "status": "ok" if completed else "error",
                    "error_code": err_code,
                    "error_message": err_msg,
                })
                _emit_trace(request, trace_event)
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "X-Tomato-Request-Id": request_id,
            "X-Tomato-Served-Provider": selected.name,
            "X-Tomato-Served-Model": model,
        },
    )


def _sse_chunk(
    chunk: dict[str, Any],
    response_id: str,
    created: int,
    model: str,
) -> str:
    normalized = dict(chunk)
    normalized.setdefault("id", response_id)
    normalized.setdefault("object", "chat.completion.chunk")
    normalized.setdefault("created", created)
    normalized.setdefault("model", model)
    return f"data: {json.dumps(normalized, separators=(',', ':'))}\n\n"
