import json
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse, StreamingResponse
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
) -> list[ChatProvider]:
    exact = [candidate for candidate in candidates if candidate.model == requested_model]
    if exact:
        return exact + [candidate for candidate in candidates if candidate not in exact]
    # Unknown model identifiers, including "auto", use the team's routing policy.
    if policy == "cheapest":
        order_by_cost = getattr(registry, "order_by_configured_cost", None)
        if callable(order_by_cost):
            return order_by_cost(candidates)
        return candidates
    # Latency and quality ranking use observations/configuration added in Phase 2.
    return candidates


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


@router.post("/v1/chat/completions")
async def chat_completions(
    body: ChatCompletionRequest,
    request: Request,
    team: Team = Depends(authenticate_team),
    session: AsyncSession = Depends(get_session),
    x_tomato_chaos: str | None = Header(default=None, alias="X-Tomato-Chaos"),
) -> Any:
    settings = get_settings()
    registry: ProviderRegistry = request.app.state.providers
    candidates = registry.configured()
    chaos_provider = _chaos_provider(x_tomato_chaos) if settings.enable_eval_hooks else None
    if chaos_provider:
        candidates = [provider for provider in candidates if provider.name != chaos_provider]

    policy_result = await session.execute(
        select(RoutingPolicy).where(RoutingPolicy.team_id == team.id)
    )
    policy = policy_result.scalar_one_or_none()
    ordered = _provider_order(
        registry, candidates, body.model, policy.strategy if policy else "cheapest"
    )
    if not ordered:
        raise _error(503, "No configured healthy provider is available", "provider_unavailable")

    payload = body.provider_payload()
    if body.stream:
        return await _stream_completion(ordered, payload)

    failures: list[ProviderError] = []
    for provider in ordered:
        try:
            return await provider.complete(payload)
        except ProviderError as exc:
            failures.append(exc)
    if failures:
        raise _provider_error_response(failures[-1])
    raise _error(503, "No provider could serve this request", "provider_unavailable")


async def _stream_completion(
    providers: list[ChatProvider],
    payload: dict[str, Any],
) -> StreamingResponse:
    selected: ChatProvider | None = None
    selected_stream: AsyncIterator[dict[str, Any]] | None = None
    first_chunk: dict[str, Any] | None = None
    last_error: ProviderError | None = None
    for provider in providers:
        stream = provider.stream(payload)
        try:
            first_chunk = await anext(stream)
        except StopAsyncIteration:
            last_error = ProviderError(provider.name, "Provider returned an empty stream", 502)
            continue
        except ProviderError as exc:
            last_error = exc
            continue
        selected, selected_stream = provider, stream
        break
    if selected is None or selected_stream is None or first_chunk is None:
        raise _provider_error_response(
            last_error or ProviderError("gateway", "No provider could start a stream", 503)
        )

    response_id = first_chunk.get("id", f"chatcmpl-{uuid.uuid4().hex}")
    created = first_chunk.get("created", int(time.time()))
    model = first_chunk.get("model", selected.model)

    async def events() -> AsyncIterator[str]:
        yield _sse_chunk(first_chunk, response_id, created, model)
        try:
            async for chunk in selected_stream:
                yield _sse_chunk(chunk, response_id, created, model)
        except ProviderError as exc:
            # Once output is emitted, do not splice a second provider into the stream.
            error = {"error": {"message": str(exc), "type": "provider_error", "code": "stream_failed"}}
            yield f"data: {json.dumps(error, separators=(',', ':'))}\n\n"
            return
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
