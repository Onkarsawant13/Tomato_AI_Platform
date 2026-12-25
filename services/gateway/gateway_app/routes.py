import asyncio
import json
import random
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse, StreamingResponse
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from gateway_app.provider_registry import ProviderRegistry
from tomato_shared.db import get_session
from tomato_shared.models import ApiKey, RoutingPolicy, Team
from tomato_shared.providers.base import ChatProvider, ProviderError
from tomato_shared.schemas import ChatCompletionRequest
from tomato_shared.security import hash_api_key, secure_hash_matches
from tomato_shared.settings import get_settings

router = APIRouter()


class APIError(Exception):
    def __init__(self, status_code: int, message: str, code: str):
        self.status_code = status_code
        self.message = message
        self.code = code


def _error(status: int, message: str, code: str) -> APIError:
    return APIError(status, message, code)


async def api_error_handler(_: Request, exc: APIError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": {"message": exc.message, "type": "gateway_error", "code": exc.code}},
    )


async def authenticate_team(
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
        if callable(order_by_cost):
            ranked = order_by_cost(candidates, payload)
        else:
            ranked = list(candidates)
    elif policy == "fastest":
        order_by_latency = getattr(registry, "order_by_observed_latency", None)
        ranked = (
            order_by_latency(candidates, observed_latency)
            if callable(order_by_latency)
            else sorted(candidates, key=lambda provider: ({"gemini": 0, "groq": 1}.get(provider.name, 2), provider.name))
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
    return _error(status, str(error), "provider_error")


def _transient(error: ProviderError) -> bool:
    return error.status_code in {408, 429, 502, 503, 504} or error.status_code >= 500


def _provider_timeout(settings: Any, provider: ChatProvider) -> float:
    return getattr(
        settings,
        f"{provider.name}_provider_timeout_seconds",
        getattr(settings, "provider_timeout_seconds", 35.0),
    )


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


async def _provider_completion(
    request: Request,
    providers: list[ChatProvider],
    payload: dict[str, Any],
    settings: Any,
    deadline: float,
) -> dict[str, Any]:
    resilience = request.app.state.resilience
    last_error: ProviderError | None = None
    loop = asyncio.get_running_loop()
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
            started = loop.time()
            try:
                async with asyncio.timeout(
                    min(_provider_timeout(settings, provider), remaining)
                ):
                    completion = await provider.complete(payload)
            except TimeoutError:
                error = ProviderError(provider.name, f"{provider.name} request timed out", 504)
            except ProviderError as exc:
                error = exc
            else:
                elapsed = loop.time() - started
                await resilience.record_success(provider.name, elapsed * 1000)
                if loop.time() >= deadline:
                    raise _provider_error_response(
                        ProviderError("gateway", "Request deadline exceeded", 504)
                    )
                return completion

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
    providers: list[ChatProvider],
    payload: dict[str, Any],
    settings: Any,
    deadline: float,
) -> tuple[ChatProvider, AsyncIterator[dict[str, Any]], dict[str, Any]]:
    resilience = request.app.state.resilience
    last_error: ProviderError | None = None
    loop = asyncio.get_running_loop()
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
                        return provider, stream, first_chunk
            finally:
                if not keep_stream:
                    await stream.aclose()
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


@router.post("/v1/chat/completions")
async def chat_completions(
    body: ChatCompletionRequest,
    request: Request,
    team: Team = Depends(authenticate_team),
    session: AsyncSession = Depends(get_session),
    x_tomato_chaos: str | None = Header(default=None, alias="X-Tomato-Chaos"),
    x_tomato_route: str | None = Header(default=None, alias="X-Tomato-Route"),
) -> Any:
    settings = get_settings()
    registry: ProviderRegistry = request.app.state.providers
    deadline = asyncio.get_running_loop().time() + getattr(
        settings, "request_deadline_seconds", 90.0
    )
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
    payload = body.provider_payload()
    ordered = _provider_order(
        registry,
        candidates,
        body.model,
        policy.strategy if policy else "cheapest",
        policy.quality_scores if policy else None,
        payload,
        {
            name: values.get("observed_latency_ms")
            for name, values in provider_health.items()
        },
    )
    if not ordered:
        raise _error(503, "No configured healthy provider is available", "provider_unavailable")

    try:
        if body.stream:
            return await _stream_completion(request, ordered, payload, settings, deadline)
        return await _provider_completion(request, ordered, payload, settings, deadline)
    except RedisError as exc:
        raise _error(
            503,
            "Shared provider resilience state is unavailable",
            "resilience_unavailable",
        ) from exc


async def _stream_completion(
    request: Request,
    providers: list[ChatProvider],
    payload: dict[str, Any],
    settings: Any,
    deadline: float,
) -> StreamingResponse:
    selected, selected_stream, first_chunk = await _provider_stream_start(
        request, providers, payload, settings, deadline
    )

    response_id = first_chunk.get("id", f"chatcmpl-{uuid.uuid4().hex}")
    created = first_chunk.get("created", int(time.time()))
    model = first_chunk.get("model", selected.model)

    async def events() -> AsyncIterator[str]:
        try:
            yield _sse_chunk(first_chunk, response_id, created, model)
            while True:
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise ProviderError("gateway", "Request deadline exceeded", 504)
                try:
                    async with asyncio.timeout(
                        min(
                            _provider_timeout(settings, selected),
                            remaining,
                        )
                    ):
                        chunk = await anext(selected_stream)
                except StopAsyncIteration:
                    break
                except TimeoutError as exc:
                    raise ProviderError(
                        selected.name, f"{selected.name} stream timed out", 504
                    ) from exc
                yield _sse_chunk(chunk, response_id, created, model)
        except ProviderError as exc:
            await request.app.state.resilience.record_failure(selected.name)
            error = {"error": {"message": str(exc), "type": "provider_error", "code": "stream_failed"}}
            yield f"data: {json.dumps(error, separators=(',', ':'))}\n\n"
            return
        finally:
            await selected_stream.aclose()
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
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
