import asyncio
import hmac
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from redis.exceptions import RedisError
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from tomato_shared.budgets import current_budget_period, inr_to_micro_inr, micro_inr_to_inr_str
from tomato_shared.db import get_session
from tomato_shared.models import (
    ApiKey,
    EvalCase,
    EvalDataset,
    Evaluation,
    EvaluationResult,
    PolicyViolation,
    Prompt,
    PromptVersion,
    RoutingPolicy,
    Team,
    TraceRecord,
    UsageLedger,
)
from tomato_shared.prompts import PromptError, create_prompt_with_version, promote_prompt_version
from tomato_shared.schemas import (
    AdminTeamCreateRequest,
    EvalDatasetCreateRequest,
    EvalTeamRequest,
    EvaluationCreateRequest,
    GovernanceUpdateRequest,
    PromptCreateRequest,
    PromptPromoteRequest,
    PublicDemoChatRequest,
    RoutingPolicyRequest,
)
from tomato_shared.security import create_api_key, hash_api_key, secure_hash_matches
from tomato_shared.semantic_cache import get_cache_analytics
from tomato_shared.settings import get_settings
from tomato_shared.tracing import (
    TRACE_DLQ_KEY,
    TRACE_STREAM_KEY,
    compute_percentile,
    format_prometheus_metrics,
    get_trace_stream_backlog,
)

router = APIRouter()
ACTIVE_PROVIDERS = ("gemini", "groq")


def _require_admin(authorization: str | None) -> None:
    expected = get_settings().admin_api_key
    supplied = authorization[7:].strip() if authorization and authorization.startswith("Bearer ") else ""
    if not expected or not supplied or not hmac.compare_digest(supplied, expected):
        raise HTTPException(status_code=401, detail="Admin authentication required")


@router.get("/api/admin/teams/{team_id}/routing-policies")
async def get_routing_policies(
    team_id: uuid.UUID,
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> dict[str, list[dict[str, object]]]:
    _require_admin(authorization)
    team = await session.get(Team, team_id)
    if team is None:
        raise HTTPException(status_code=404, detail="Team not found")
    rows = await session.scalars(
        select(RoutingPolicy).where(RoutingPolicy.team_id == team_id).order_by(RoutingPolicy.route)
    )
    return {"policies": [
        {"route": row.route, "strategy": row.strategy, "quality_scores": row.quality_scores}
        for row in rows
    ]}


@router.put("/api/admin/teams/{team_id}/routing-policies")
async def put_routing_policy(
    team_id: uuid.UUID,
    policy: RoutingPolicyRequest,
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> dict[str, object]:
    _require_admin(authorization)
    if await session.get(Team, team_id) is None:
        raise HTTPException(status_code=404, detail="Team not found")
    row = await session.scalar(
        select(RoutingPolicy).where(
            RoutingPolicy.team_id == team_id,
            RoutingPolicy.route == policy.route,
        )
    )
    if row is None:
        row = RoutingPolicy(team_id=team_id, route=policy.route)
        session.add(row)
    row.strategy = policy.strategy
    row.quality_scores = policy.quality_scores
    await session.commit()
    return {"route": row.route, "strategy": row.strategy, "quality_scores": row.quality_scores}


@router.get("/api/admin/teams")
async def list_admin_teams(
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> dict[str, list[dict[str, object]]]:
    _require_admin(authorization)
    teams = (await session.scalars(select(Team).order_by(desc(Team.created_at), Team.name))).all()
    key_rows = (
        await session.execute(
            select(ApiKey.team_id, ApiKey.revoked, func.count(ApiKey.id)).group_by(
                ApiKey.team_id, ApiKey.revoked
            )
        )
    ).all()
    active_counts: dict[uuid.UUID, int] = {}
    revoked_counts: dict[uuid.UUID, int] = {}
    for t_id, is_revoked, cnt in key_rows:
        if is_revoked:
            revoked_counts[t_id] = int(cnt)
        else:
            active_counts[t_id] = int(cnt)
    return {
        "teams": [
            {
                "id": str(team.id),
                "name": team.name,
                "rpm_limit": team.rpm_limit,
                "budget_inr": micro_inr_to_inr_str(inr_to_micro_inr(team.budget_inr)),
                "token_budget": team.token_budget,
                "blocked_topics": team.blocked_topics,
                "active_api_keys": active_counts.get(team.id, 0),
                "revoked_api_keys": revoked_counts.get(team.id, 0),
                "created_at": team.created_at.isoformat() if team.created_at else None,
            }
            for team in teams
        ]
    }


@router.post("/api/admin/teams", status_code=201)
async def create_admin_team(
    body: AdminTeamCreateRequest,
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> dict[str, object]:
    _require_admin(authorization)
    clean_name = body.name.strip()
    existing = await session.scalar(select(Team.id).where(Team.name == clean_name))
    if existing is not None:
        raise HTTPException(status_code=409, detail=f"Team '{clean_name}' already exists")
    raw_key, key_hash, key_prefix = create_api_key(get_settings().api_key_pepper)
    team = Team(
        name=clean_name,
        rpm_limit=body.rpm_limit,
        budget_inr=body.budget_inr,
        token_budget=body.token_budget,
        blocked_topics=body.blocked_topics,
    )
    session.add(team)
    await session.flush()
    key_row = ApiKey(team_id=team.id, key_hash=key_hash, key_prefix=key_prefix)
    session.add(key_row)
    session.add(RoutingPolicy(team_id=team.id, strategy=body.default_strategy, route="default"))
    await session.commit()
    return {
        "id": str(team.id),
        "name": team.name,
        "rpm_limit": team.rpm_limit,
        "budget_inr": micro_inr_to_inr_str(inr_to_micro_inr(team.budget_inr)),
        "token_budget": team.token_budget,
        "blocked_topics": team.blocked_topics,
        "default_strategy": body.default_strategy,
        "key_id": str(key_row.id),
        "key_prefix": key_prefix,
        "api_key": raw_key,
    }


@router.get("/api/admin/teams/{team_id}/api-keys")
async def list_team_api_keys(
    team_id: uuid.UUID,
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> dict[str, list[dict[str, object]]]:
    _require_admin(authorization)
    if await session.get(Team, team_id) is None:
        raise HTTPException(status_code=404, detail="Team not found")
    rows = (
        await session.scalars(
            select(ApiKey).where(ApiKey.team_id == team_id).order_by(desc(ApiKey.created_at))
        )
    ).all()
    return {
        "api_keys": [
            {
                "id": str(k.id),
                "key_prefix": k.key_prefix,
                "revoked": k.revoked,
                "created_at": k.created_at.isoformat() if k.created_at else None,
            }
            for k in rows
        ]
    }


@router.post("/api/admin/teams/{team_id}/api-keys", status_code=201)
async def create_team_api_key(
    team_id: uuid.UUID,
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> dict[str, object]:
    _require_admin(authorization)
    if await session.get(Team, team_id) is None:
        raise HTTPException(status_code=404, detail="Team not found")
    raw_key, key_hash, key_prefix = create_api_key(get_settings().api_key_pepper)
    key_row = ApiKey(team_id=team_id, key_hash=key_hash, key_prefix=key_prefix)
    session.add(key_row)
    await session.commit()
    return {
        "id": str(key_row.id),
        "key_prefix": key_prefix,
        "revoked": False,
        "api_key": raw_key,
    }


@router.post("/api/admin/teams/{team_id}/api-keys/{key_id}/revoke")
async def revoke_team_api_key(
    team_id: uuid.UUID,
    key_id: uuid.UUID,
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> dict[str, object]:
    _require_admin(authorization)
    key_row = await session.scalar(
        select(ApiKey).where(ApiKey.id == key_id, ApiKey.team_id == team_id)
    )
    if key_row is None:
        raise HTTPException(status_code=404, detail="API key not found for team")
    key_row.revoked = True
    await session.commit()
    return {"id": str(key_row.id), "key_prefix": key_row.key_prefix, "revoked": True}


@router.get("/api/admin/providers/health")
async def provider_health(
    request: Request,
    authorization: str | None = Header(default=None),
) -> dict[str, list[dict[str, object]]]:
    _require_admin(authorization)
    settings = get_settings()
    configured = {
        "gemini": bool(settings.gemini_api_key and settings.gemini_model),
        "groq": bool(settings.groq_api_key and settings.groq_model),
    }
    try:
        snapshots = await request.app.state.resilience.snapshot(list(ACTIVE_PROVIDERS))
    except RedisError as exc:
        raise HTTPException(status_code=503, detail="Provider health state unavailable") from exc
    return {
        "providers": [
            {
                "name": name,
                "configured": configured[name],
                "availability": (
                    snapshots[name]["availability"] if configured[name] else "unconfigured"
                ),
                "circuit_state": snapshots[name]["circuit_state"],
                "observed_latency_ms": snapshots[name]["observed_latency_ms"],
                "failure_count": snapshots[name]["failure_count"],
                "fallback_count": snapshots[name]["fallback_count"],
            }
            for name in ACTIVE_PROVIDERS
        ]
    }


@router.post("/api/eval/team")
async def create_eval_team(
    configuration: EvalTeamRequest | None = None,
    session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    config = configuration or EvalTeamRequest()
    raw_key, key_hash, key_prefix = create_api_key(get_settings().api_key_pepper)
    team = Team(
        name=f"eval-{uuid.uuid4().hex}",
        rpm_limit=config.rpm,
        budget_inr=config.budget_inr,
        token_budget=config.token_budget,
        blocked_topics=config.blocked_topics,
    )
    session.add(team)
    await session.flush()
    session.add(ApiKey(team_id=team.id, key_hash=key_hash, key_prefix=key_prefix))
    session.add(RoutingPolicy(team_id=team.id, strategy="cheapest", route="default"))
    await session.commit()
    return {"api_key": raw_key}


@router.get("/api/eval/providers")
async def eval_providers() -> dict[str, list[str]]:
    return {"providers": ["gemini", "groq"]}


# ---------------------------------------------------------------------------
# Public Demo Portal APIs (strictly rate-limited, zero private data exposed)
# ---------------------------------------------------------------------------

_demo_concurrency = asyncio.Semaphore(2)


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded:
        return forwarded.split(",")[0].strip()[:64]
    if request.client and request.client.host:
        return request.client.host[:64]
    return "unknown"


async def _consume_public_quota(
    request: Request,
    *,
    bucket: str,
    limit: int,
    window_seconds: int,
) -> tuple[bool, int]:
    """Atomic Redis fixed-window counter. Fails closed if Redis is unavailable."""
    resilience = getattr(request.app.state, "resilience", None)
    redis = getattr(resilience, "redis", None)
    if redis is None:
        raise HTTPException(status_code=503, detail="Rate-limit coordination unavailable")
    try:
        count = int(await redis.incr(bucket))
        if count == 1:
            await redis.expire(bucket, window_seconds)
        if count > limit:
            ttl = max(1, int(await redis.ttl(bucket)))
            return False, ttl
        return True, max(0, limit - count)
    except RedisError as exc:
        raise HTTPException(status_code=503, detail="Rate-limit coordination unavailable") from exc


@router.get("/api/public/demo/status")
async def public_demo_status() -> dict[str, object]:
    settings = get_settings()
    return {
        "status": "ok",
        "providers": list(ACTIVE_PROVIDERS),
        "live_demo_enabled": bool(settings.hackathon_demo_api_key),
        "eval_hooks_enabled": bool(settings.enable_eval_hooks),
        "limits": {
            "demo_rpm_per_ip": getattr(settings, "demo_chat_per_ip_rpm", 5),
            "demo_global_hourly": getattr(settings, "demo_chat_global_hourly_limit", 60),
            "demo_max_output_tokens": getattr(settings, "demo_max_output_tokens", 256),
            "self_service_keys_per_ip_hourly": getattr(settings, "demo_key_per_ip_hourly_limit", 2),
            "self_service_key_ttl_hours": getattr(settings, "demo_key_ttl_hours", 24),
            "self_service_key_rpm": 5,
            "self_service_key_budget_inr": "2.00",
            "self_service_key_token_budget": 10000,
        },
    }


@router.post("/api/public/demo/key", status_code=201)
async def create_public_demo_key(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict[str, object]:
    """Self-service restricted demo API key (isolated team, strict Redis quotas, 24h expiry)."""
    settings = get_settings()
    ip = _client_ip(request)
    ip_ok, ip_wait = await _consume_public_quota(
        request,
        bucket=f"tomato:demo:key:ip:{ip}",
        limit=getattr(settings, "demo_key_per_ip_hourly_limit", 2),
        window_seconds=3600,
    )
    if not ip_ok:
        raise HTTPException(
            status_code=429,
            detail=f"Demo key limit reached for your client. Retry in {ip_wait}s.",
            headers={"Retry-After": str(ip_wait)},
        )
    global_ok, global_wait = await _consume_public_quota(
        request,
        bucket="tomato:demo:key:global",
        limit=getattr(settings, "demo_key_global_daily_limit", 50),
        window_seconds=86400,
    )
    if not global_ok:
        raise HTTPException(
            status_code=429,
            detail=f"Daily global demo key limit reached. Retry in {global_wait}s.",
            headers={"Retry-After": str(global_wait)},
        )

    ttl_hours = getattr(settings, "demo_key_ttl_hours", 24)
    expires_at = datetime.now(timezone.utc) + timedelta(hours=ttl_hours)
    raw_key, key_hash, key_prefix = create_api_key(settings.api_key_pepper)
    team = Team(
        name=f"demo-{uuid.uuid4().hex[:12]}",
        rpm_limit=5,
        budget_inr=Decimal("2"),
        token_budget=10_000,
        blocked_topics=["medical advice", "insider trading"],
    )
    session.add(team)
    await session.flush()
    session.add(
        ApiKey(
            team_id=team.id,
            key_hash=key_hash,
            key_prefix=key_prefix,
            expires_at=expires_at,
        )
    )
    session.add(RoutingPolicy(team_id=team.id, route="default", strategy="cheapest"))
    await session.commit()
    return {
        "team_name": team.name,
        "key_prefix": key_prefix,
        "api_key": raw_key,
        "rpm_limit": 5,
        "budget_inr": "2.000000",
        "token_budget": 10_000,
        "expires_at": expires_at.isoformat(),
    }


@router.post("/api/public/demo/chat")
async def public_demo_chat(
    body: PublicDemoChatRequest,
    request: Request,
) -> dict[str, object]:
    """Restricted public demo chat routed strictly through Tomato Gateway using server-side demo key."""
    settings = get_settings()
    demo_key = settings.hackathon_demo_api_key
    if not demo_key:
        raise HTTPException(
            status_code=503,
            detail="Public live demo key is not configured yet. Run scripts/provision_demo_team.py on the server or use the Developer Portal with a demo key.",
        )

    ip = _client_ip(request)
    ip_ok, ip_wait = await _consume_public_quota(
        request,
        bucket=f"tomato:demo:chat:ip:{ip}",
        limit=getattr(settings, "demo_chat_per_ip_rpm", 5),
        window_seconds=60,
    )
    if not ip_ok:
        raise HTTPException(
            status_code=429,
            detail=f"Public demo rate limit reached ({getattr(settings, 'demo_chat_per_ip_rpm', 5)} req/min). Retry in {ip_wait}s.",
            headers={"Retry-After": str(ip_wait)},
        )
    global_ok, global_wait = await _consume_public_quota(
        request,
        bucket="tomato:demo:chat:global",
        limit=getattr(settings, "demo_chat_global_hourly_limit", 60),
        window_seconds=3600,
    )
    if not global_ok:
        raise HTTPException(
            status_code=429,
            detail=f"Hourly public demo quota exhausted. Retry in {global_wait}s.",
            headers={"Retry-After": str(global_wait)},
        )

    if _demo_concurrency.locked():
        raise HTTPException(status_code=429, detail="Public demo is busy; please retry in a moment.")

    max_tokens = getattr(settings, "demo_max_output_tokens", 256)
    gateway_url = f"{settings.gateway_internal_url.rstrip('/')}/v1/chat/completions"
    async with _demo_concurrency:
        async with httpx.AsyncClient(timeout=45.0) as client:
            resp = await client.post(
                gateway_url,
                headers={
                    "Authorization": f"Bearer {demo_key}",
                    "X-Tomato-Route": body.route,
                    "Content-Type": "application/json",
                },
                json={
                    "model": body.model,
                    "messages": [{"role": "user", "content": body.message}],
                    "max_completion_tokens": max_tokens,
                    "stream": False,
                },
            )
    if resp.status_code >= 400:
        raise HTTPException(status_code=resp.status_code, detail=resp.text[:300])
    data = resp.json()
    content = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    return {
        "content": content,
        "provider": resp.headers.get("X-Tomato-Served-Provider"),
        "model": resp.headers.get("X-Tomato-Served-Model") or data.get("model"),
        "cache": resp.headers.get("X-Tomato-Cache") or "miss",
        "request_id": resp.headers.get("X-Tomato-Request-Id"),
        "usage": data.get("usage"),
    }


# ---------------------------------------------------------------------------
# Developer Portal APIs (team-scoped strictly from validated Bearer API key)
# ---------------------------------------------------------------------------

async def _authenticate_team_key(
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> tuple[Team, ApiKey]:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="A valid team Bearer API key is required")
    raw_key = authorization[7:].strip()
    if not raw_key or len(raw_key) > 256:
        raise HTTPException(status_code=401, detail="A valid team Bearer API key is required")
    digest = hash_api_key(raw_key, get_settings().api_key_pepper)
    api_key = await session.scalar(
        select(ApiKey)
        .options(selectinload(ApiKey.team))
        .where(ApiKey.key_hash == digest, ApiKey.revoked.is_(False))
    )
    if api_key is None or not secure_hash_matches(digest, api_key.key_hash):
        raise HTTPException(status_code=401, detail="Invalid or revoked team API key")
    if api_key.expires_at is not None:
        exp = api_key.expires_at if api_key.expires_at.tzinfo else api_key.expires_at.replace(tzinfo=timezone.utc)
        if exp <= datetime.now(timezone.utc):
            raise HTTPException(status_code=401, detail="Team API key has expired")
    return api_key.team, api_key


@router.get("/api/team/me")
async def team_me(
    request: Request,
    auth: tuple[Team, ApiKey] = Depends(_authenticate_team_key),
    session: AsyncSession = Depends(get_session),
) -> dict[str, object]:
    """Return authenticated team's own profile, quotas, cache rate, and latency summary."""
    team, api_key = auth
    settings = get_settings()
    period = current_budget_period(mode=getattr(settings, "budget_period", "monthly"))
    limiter = getattr(request.app.state, "budget_limiter", None)
    snap = {
        "spent_micro_inr": 0,
        "reserved_micro_inr": 0,
        "conservative_hold_micro_inr": 0,
        "spent_tokens": 0,
        "reserved_tokens": 0,
        "conservative_hold_tokens": 0,
    }
    if limiter is not None:
        try:
            await limiter.ensure_hydrated(session, team.id, period)
            snap = await limiter.snapshot(team.id, period)
        except RedisError:
            pass

    budget_micro = inr_to_micro_inr(team.budget_inr)
    used_micro = snap["spent_micro_inr"] + snap["reserved_micro_inr"] + snap["conservative_hold_micro_inr"]
    remaining_micro = max(0, budget_micro - used_micro) if budget_micro is not None else None
    used_tokens = snap["spent_tokens"] + snap["reserved_tokens"] + snap["conservative_hold_tokens"]
    remaining_tokens = max(0, team.token_budget - used_tokens) if team.token_budget is not None else None

    traces = (
        await session.scalars(
            select(TraceRecord)
            .where(TraceRecord.team_id == team.id)
            .order_by(desc(TraceRecord.created_at))
            .limit(200)
        )
    ).all()
    lats = [t.total_latency_ms for t in traces if t.total_latency_ms is not None]
    cache_stats = await get_cache_analytics(session, team_id=team.id)

    return {
        "team_id": str(team.id),
        "team_name": team.name,
        "key_prefix": api_key.key_prefix,
        "key_expires_at": api_key.expires_at.isoformat() if api_key.expires_at else None,
        "rpm_limit": team.rpm_limit,
        "budget_period": period,
        "budget_inr": micro_inr_to_inr_str(budget_micro),
        "remaining_inr": micro_inr_to_inr_str(remaining_micro),
        "spent_reference_inr": micro_inr_to_inr_str(snap["spent_micro_inr"]),
        "token_budget": team.token_budget,
        "remaining_tokens": remaining_tokens,
        "spent_tokens": snap["spent_tokens"],
        "requests_made": len(traces),
        "p50_latency_ms": compute_percentile(lats, 50),
        "cache_hit_rate": cache_stats["hit_rate"],
        "eval_hooks_enabled": bool(settings.enable_eval_hooks),
        "cost_basis": "reference",
    }


@router.get("/api/team/traces")
async def team_own_traces(
    status: str | None = Query(default=None),
    provider: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=100),
    auth: tuple[Team, ApiKey] = Depends(_authenticate_team_key),
    session: AsyncSession = Depends(get_session),
) -> dict[str, list[dict[str, object]]]:
    team, _ = auth
    stmt = select(TraceRecord).where(TraceRecord.team_id == team.id)
    if status:
        stmt = stmt.where(TraceRecord.status == status)
    if provider:
        stmt = stmt.where(TraceRecord.provider == provider)
    rows = (await session.scalars(stmt.order_by(desc(TraceRecord.created_at)).limit(limit))).all()
    return {
        "traces": [
            {
                "request_id": r.request_id,
                "route": r.route,
                "policy": r.policy,
                "provider": r.provider,
                "model": r.model,
                "status": r.status,
                "status_code": r.status_code,
                "total_latency_ms": r.total_latency_ms,
                "input_tokens": r.input_tokens,
                "output_tokens": r.output_tokens,
                "cache_hit": r.cache_hit,
                "cache_match_type": r.cache_match_type,
                "reference_cost_inr": micro_inr_to_inr_str(r.reference_cost_micro_inr),
                "prompt_version": r.prompt_version,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]
    }


@router.get("/api/team/usage-ledger")
async def team_own_usage_ledger(
    limit: int = Query(default=50, ge=1, le=100),
    auth: tuple[Team, ApiKey] = Depends(_authenticate_team_key),
    session: AsyncSession = Depends(get_session),
) -> dict[str, list[dict[str, object]]]:
    team, _ = auth
    rows = (
        await session.scalars(
            select(UsageLedger)
            .where(UsageLedger.team_id == team.id)
            .order_by(desc(UsageLedger.created_at))
            .limit(limit)
        )
    ).all()
    return {
        "entries": [
            {
                "id": str(row.id),
                "request_id": row.request_id,
                "attempt_type": row.attempt_type,
                "provider": row.provider,
                "model": row.model,
                "input_tokens": row.input_tokens,
                "output_tokens": row.output_tokens,
                "usage_status": row.usage_status,
                "reference_cost_inr": micro_inr_to_inr_str(row.reference_cost_micro_inr),
                "cost_basis": row.cost_basis,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
            for row in rows
        ]
    }


@router.get("/api/admin/teams/{team_id}/governance")
async def get_team_governance(
    team_id: uuid.UUID,
    request: Request,
    period: str | None = Query(default=None),
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> dict[str, object]:
    _require_admin(authorization)
    team = await session.get(Team, team_id)
    if team is None:
        raise HTTPException(status_code=404, detail="Team not found")
    settings = get_settings()
    active_period = period or current_budget_period(mode=getattr(settings, "budget_period", "monthly"))
    limiter = getattr(request.app.state, "budget_limiter", None)
    snap = {
        "spent_micro_inr": 0,
        "reserved_micro_inr": 0,
        "conservative_hold_micro_inr": 0,
        "spent_tokens": 0,
        "reserved_tokens": 0,
        "conservative_hold_tokens": 0,
    }
    if limiter is not None:
        try:
            await limiter.ensure_hydrated(session, team.id, active_period)
            snap = await limiter.snapshot(team.id, active_period)
        except RedisError as exc:
            raise HTTPException(status_code=503, detail="Budget state unavailable") from exc

    budget_micro = inr_to_micro_inr(team.budget_inr)
    used_micro = (
        snap["spent_micro_inr"]
        + snap["reserved_micro_inr"]
        + snap["conservative_hold_micro_inr"]
    )
    remaining_micro = max(0, budget_micro - used_micro) if budget_micro is not None else None
    used_tokens = (
        snap["spent_tokens"]
        + snap["reserved_tokens"]
        + snap["conservative_hold_tokens"]
    )
    remaining_tokens = (
        max(0, team.token_budget - used_tokens) if team.token_budget is not None else None
    )
    return {
        "team_id": str(team.id),
        "team_name": team.name,
        "budget_period": active_period,
        "rpm_limit": team.rpm_limit,
        "budget_inr": micro_inr_to_inr_str(budget_micro),
        "token_budget": team.token_budget,
        "guardrail_policy_version": team.guardrail_policy_version,
        "blocked_topics": team.blocked_topics,
        "usage": {
            "spent_reference_inr": micro_inr_to_inr_str(snap["spent_micro_inr"]),
            "reserved_reference_inr": micro_inr_to_inr_str(snap["reserved_micro_inr"]),
            "conservative_hold_inr": micro_inr_to_inr_str(snap["conservative_hold_micro_inr"]),
            "remaining_inr": micro_inr_to_inr_str(remaining_micro),
            "spent_tokens": snap["spent_tokens"],
            "reserved_tokens": snap["reserved_tokens"],
            "conservative_hold_tokens": snap["conservative_hold_tokens"],
            "remaining_tokens": remaining_tokens,
            "cost_basis": "reference",
        },
    }


@router.put("/api/admin/teams/{team_id}/governance")
async def update_team_governance(
    team_id: uuid.UUID,
    body: GovernanceUpdateRequest,
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> dict[str, object]:
    _require_admin(authorization)
    team = await session.get(Team, team_id)
    if team is None:
        raise HTTPException(status_code=404, detail="Team not found")
    fields_set = body.model_fields_set
    if "rpm_limit" in fields_set:
        team.rpm_limit = body.rpm_limit
    if "budget_inr" in fields_set:
        team.budget_inr = body.budget_inr
    if "token_budget" in fields_set:
        team.token_budget = body.token_budget
    if "blocked_topics" in fields_set and body.blocked_topics is not None:
        if body.blocked_topics != team.blocked_topics:
            team.blocked_topics = body.blocked_topics
            team.guardrail_policy_version = (team.guardrail_policy_version or 1) + 1
    await session.commit()
    return {
        "team_id": str(team.id),
        "rpm_limit": team.rpm_limit,
        "budget_inr": micro_inr_to_inr_str(inr_to_micro_inr(team.budget_inr)),
        "token_budget": team.token_budget,
        "guardrail_policy_version": team.guardrail_policy_version,
        "blocked_topics": team.blocked_topics,
    }


@router.get("/api/admin/teams/{team_id}/usage-ledger")
async def get_usage_ledger(
    team_id: uuid.UUID,
    period: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> dict[str, list[dict[str, object]]]:
    _require_admin(authorization)
    if await session.get(Team, team_id) is None:
        raise HTTPException(status_code=404, detail="Team not found")
    stmt = select(UsageLedger).where(UsageLedger.team_id == team_id)
    if period:
        stmt = stmt.where(UsageLedger.budget_period == period)
    rows = await session.scalars(stmt.order_by(desc(UsageLedger.created_at)).limit(limit))
    return {
        "entries": [
            {
                "id": str(row.id),
                "request_id": row.request_id,
                "budget_period": row.budget_period,
                "attempt_type": row.attempt_type,
                "provider": row.provider,
                "model": row.model,
                "input_tokens": row.input_tokens,
                "output_tokens": row.output_tokens,
                "total_tokens": row.total_tokens,
                "usage_details": row.usage_details,
                "usage_status": row.usage_status,
                "reference_cost_inr": micro_inr_to_inr_str(row.reference_cost_micro_inr),
                "actual_billed_cost_inr": micro_inr_to_inr_str(row.actual_billed_cost_micro_inr),
                "cost_basis": row.cost_basis,
                "price_source": row.price_source,
                "price_as_of": row.price_as_of,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
            for row in rows
        ]
    }


@router.get("/api/admin/policy-violations")
async def list_policy_violations(
    team_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> dict[str, list[dict[str, object]]]:
    _require_admin(authorization)
    stmt = select(PolicyViolation)
    if team_id is not None:
        stmt = stmt.where(PolicyViolation.team_id == team_id)
    rows = await session.scalars(stmt.order_by(desc(PolicyViolation.created_at)).limit(limit))
    return {
        "violations": [
            {
                "id": str(row.id),
                "request_id": row.request_id,
                "team_id": str(row.team_id),
                "violation_type": row.violation_type,
                "rule": row.rule,
                "details": row.details,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
            for row in rows
        ]
    }


@router.get("/api/admin/cache/analytics")
async def cache_analytics(
    team_id: uuid.UUID | None = Query(default=None),
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> dict[str, object]:
    _require_admin(authorization)
    data = await get_cache_analytics(session, team_id=team_id)
    data["saved_reference_inr"] = micro_inr_to_inr_str(data["saved_reference_micro_inr"])
    return data


@router.get("/api/admin/teams/{team_id}/prompts")
async def list_prompts(
    team_id: uuid.UUID,
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> dict[str, list[dict[str, object]]]:
    _require_admin(authorization)
    if await session.get(Team, team_id) is None:
        raise HTTPException(status_code=404, detail="Team not found")
    prompts = (await session.scalars(select(Prompt).where(Prompt.team_id == team_id).order_by(Prompt.slug))).all()
    out: list[dict[str, object]] = []
    for p in prompts:
        versions = (
            await session.scalars(
                select(PromptVersion).where(PromptVersion.prompt_id == p.id).order_by(PromptVersion.version.desc())
            )
        ).all()
        out.append({
            "id": str(p.id),
            "slug": p.slug,
            "description": p.description,
            "active_version_id": str(p.active_version_id) if p.active_version_id else None,
            "active_version": next((v.version for v in versions if v.id == p.active_version_id), None),
            "versions": [
                {
                    "id": str(v.id),
                    "version": v.version,
                    "system_template": v.system_template,
                    "user_template": v.user_template,
                    "variables": v.variables,
                    "model_hint": v.model_hint,
                    "created_at": v.created_at.isoformat() if v.created_at else None,
                }
                for v in versions
            ],
        })
    return {"prompts": out}


@router.post("/api/admin/teams/{team_id}/prompts")
async def create_prompt_version_api(
    team_id: uuid.UUID,
    body: PromptCreateRequest,
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> dict[str, object]:
    _require_admin(authorization)
    if await session.get(Team, team_id) is None:
        raise HTTPException(status_code=404, detail="Team not found")
    try:
        prompt, ver = await create_prompt_with_version(
            session,
            team_id=team_id,
            slug=body.slug,
            description=body.description,
            system_template=body.system_template,
            user_template=body.user_template,
            variables=body.variables,
            model_hint=body.model_hint,
            activate=body.activate,
        )
    except PromptError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return {
        "prompt_id": str(prompt.id),
        "slug": prompt.slug,
        "version": ver.version,
        "version_id": str(ver.id),
        "variables": ver.variables,
        "active": prompt.active_version_id == ver.id,
    }


@router.post("/api/admin/teams/{team_id}/prompts/{slug}/promote")
async def promote_prompt_version_api(
    team_id: uuid.UUID,
    slug: str,
    body: PromptPromoteRequest,
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> dict[str, object]:
    _require_admin(authorization)
    if await session.get(Team, team_id) is None:
        raise HTTPException(status_code=404, detail="Team not found")
    try:
        prompt, ver = await promote_prompt_version(
            session, team_id=team_id, slug=slug, version_number=body.version
        )
    except PromptError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return {"slug": prompt.slug, "active_version": ver.version, "active_version_id": str(ver.id)}


@router.get("/api/admin/teams/{team_id}/eval-datasets")
async def list_eval_datasets(
    team_id: uuid.UUID,
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> dict[str, list[dict[str, object]]]:
    _require_admin(authorization)
    datasets = (
        await session.scalars(select(EvalDataset).where(EvalDataset.team_id == team_id).order_by(desc(EvalDataset.created_at)))
    ).all()
    out: list[dict[str, object]] = []
    for ds in datasets:
        cases = (await session.scalars(select(EvalCase).where(EvalCase.dataset_id == ds.id))).all()
        out.append({
            "id": str(ds.id),
            "name": ds.name,
            "description": ds.description,
            "case_count": len(cases),
            "created_at": ds.created_at.isoformat() if ds.created_at else None,
        })
    return {"datasets": out}


@router.post("/api/admin/teams/{team_id}/eval-datasets")
async def create_eval_dataset(
    team_id: uuid.UUID,
    body: EvalDatasetCreateRequest,
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> dict[str, object]:
    _require_admin(authorization)
    if await session.get(Team, team_id) is None:
        raise HTTPException(status_code=404, detail="Team not found")
    ds = EvalDataset(team_id=team_id, name=body.name, description=body.description)
    session.add(ds)
    await session.flush()
    for case in body.cases:
        session.add(
            EvalCase(
                dataset_id=ds.id,
                input_text=case.input_text,
                expected_output=case.expected_output,
                variables=case.variables,
            )
        )
    await session.commit()
    return {"id": str(ds.id), "name": ds.name, "case_count": len(body.cases)}


@router.get("/api/admin/teams/{team_id}/evaluations")
async def list_evaluations(
    team_id: uuid.UUID,
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> dict[str, list[dict[str, object]]]:
    _require_admin(authorization)
    rows = (
        await session.scalars(select(Evaluation).where(Evaluation.team_id == team_id).order_by(desc(Evaluation.created_at)))
    ).all()
    return {
        "evaluations": [
            {
                "id": str(ev.id),
                "dataset_id": str(ev.dataset_id),
                "status": ev.status,
                "prompt_versions": ev.prompt_versions,
                "models": ev.models,
                "total_cases": ev.total_cases,
                "completed_cases": ev.completed_cases,
                "summary": ev.summary,
                "error_message": ev.error_message,
                "created_at": ev.created_at.isoformat() if ev.created_at else None,
                "completed_at": ev.completed_at.isoformat() if ev.completed_at else None,
            }
            for ev in rows
        ]
    }


@router.post("/api/admin/teams/{team_id}/evaluations")
async def create_evaluation(
    team_id: uuid.UUID,
    body: EvaluationCreateRequest,
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> dict[str, object]:
    _require_admin(authorization)
    if await session.get(Team, team_id) is None:
        raise HTTPException(status_code=404, detail="Team not found")
    try:
        ds_uuid = uuid.UUID(body.dataset_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid dataset_id") from exc
    ds = await session.get(EvalDataset, ds_uuid)
    if ds is None or ds.team_id != team_id:
        raise HTTPException(status_code=404, detail="Dataset not found for team")
    case_count = len((await session.scalars(select(EvalCase).where(EvalCase.dataset_id == ds.id))).all())
    ev = Evaluation(
        team_id=team_id,
        dataset_id=ds.id,
        status="queued",
        prompt_versions=[t.model_dump() for t in body.prompt_versions],
        models=body.models,
        total_cases=case_count * len(body.prompt_versions) * len(body.models),
        completed_cases=0,
    )
    session.add(ev)
    await session.commit()
    return {"id": str(ev.id), "status": ev.status, "total_cases": ev.total_cases}


@router.get("/api/admin/evaluations/{evaluation_id}")
async def get_evaluation_detail(
    evaluation_id: uuid.UUID,
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> dict[str, object]:
    _require_admin(authorization)
    ev = await session.get(Evaluation, evaluation_id)
    if ev is None:
        raise HTTPException(status_code=404, detail="Evaluation not found")
    results = (
        await session.scalars(select(EvaluationResult).where(EvaluationResult.evaluation_id == ev.id))
    ).all()
    return {
        "id": str(ev.id),
        "team_id": str(ev.team_id),
        "dataset_id": str(ev.dataset_id),
        "status": ev.status,
        "prompt_versions": ev.prompt_versions,
        "models": ev.models,
        "total_cases": ev.total_cases,
        "completed_cases": ev.completed_cases,
        "summary": ev.summary,
        "error_message": ev.error_message,
        "results": [
            {
                "id": str(r.id),
                "prompt_slug": r.prompt_slug,
                "prompt_version": r.prompt_version,
                "requested_model": r.requested_model,
                "served_model": r.served_model,
                "served_provider": r.served_provider,
                "attribution_mismatch": r.attribution_mismatch,
                "output_text": r.output_text,
                "expected_output": r.expected_output,
                "passed": r.passed,
                "latency_ms": r.latency_ms,
                "input_tokens": r.input_tokens,
                "output_tokens": r.output_tokens,
                "reference_cost_inr": micro_inr_to_inr_str(r.reference_cost_micro_inr),
                "error": r.error,
            }
            for r in results
        ],
    }


@router.get("/api/admin/metrics/overview")
async def metrics_overview(
    request: Request,
    team_id: uuid.UUID | None = Query(default=None),
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> dict[str, object]:
    _require_admin(authorization)
    stmt = select(TraceRecord)
    if team_id is not None:
        stmt = stmt.where(TraceRecord.team_id == team_id)
    traces = (await session.scalars(stmt.order_by(desc(TraceRecord.created_at)).limit(1000))).all()
    total = len(traces)
    latencies = [t.total_latency_ms for t in traces if t.total_latency_ms is not None]
    overheads = [t.gateway_overhead_ms for t in traces if t.gateway_overhead_ms is not None]
    ttfts = [t.ttft_ms for t in traces if t.ttft_ms is not None]
    errors = sum(1 for t in traces if t.status in {"error", "rate_limited", "blocked"} or t.status_code >= 400)
    fallbacks = sum(1 for t in traces if t.fallback_used)

    cache_data = await get_cache_analytics(session, team_id=team_id)

    ledger_stmt = (
        select(
            UsageLedger.team_id,
            Team.name,
            func.coalesce(func.sum(UsageLedger.reference_cost_micro_inr), 0),
            func.coalesce(func.sum(UsageLedger.input_tokens), 0),
            func.coalesce(func.sum(UsageLedger.output_tokens), 0),
        )
        .join(Team, Team.id == UsageLedger.team_id)
        .where(UsageLedger.usage_status == "reported")
        .group_by(UsageLedger.team_id, Team.name)
    )
    if team_id is not None:
        ledger_stmt = ledger_stmt.where(UsageLedger.team_id == team_id)
    spend_rows = (await session.execute(ledger_stmt)).all()

    backlog_info = {
        "backlog": 0,
        "lag": 0,
        "pending": 0,
        "retained": 0,
        "dlq_length": 0,
    }
    resilience = getattr(request.app.state, "resilience", None)
    if resilience is not None and hasattr(resilience, "redis"):
        try:
            backlog_info = await get_trace_stream_backlog(
                resilience.redis,
                stream_key=TRACE_STREAM_KEY,
                dlq_key=TRACE_DLQ_KEY,
            )
        except Exception:
            pass

    return {
        "total_requests": total,
        "error_count": errors,
        "error_rate": (errors / total) if total > 0 else 0.0,
        "p50_latency_ms": compute_percentile(latencies, 50),
        "p95_latency_ms": compute_percentile(latencies, 95),
        "avg_gateway_overhead_ms": (sum(overheads) / len(overheads)) if overheads else None,
        "avg_ttft_ms": (sum(ttfts) / len(ttfts)) if ttfts else None,
        "fallback_count": fallbacks,
        "fallback_rate": (fallbacks / total) if total > 0 else 0.0,
        "total_input_tokens": sum(int(r[3]) for r in spend_rows),
        "total_output_tokens": sum(int(r[4]) for r in spend_rows),
        "cache": cache_data,
        "spend_by_team": [
            {
                "team_id": str(r[0]),
                "team_name": r[1],
                "reference_spend_inr": micro_inr_to_inr_str(int(r[2])),
                "input_tokens": int(r[3]),
                "output_tokens": int(r[4]),
                "cost_basis": "reference",
            }
            for r in spend_rows
        ],
        "trace_stream_backlog": backlog_info["backlog"],
        "trace_stream_lag": backlog_info["lag"],
        "trace_stream_pending": backlog_info["pending"],
        "trace_stream_retained": backlog_info["retained"],
        "trace_dlq_length": backlog_info["dlq_length"],
    }


@router.get("/api/admin/traces")
async def list_traces(
    team_id: uuid.UUID | None = Query(default=None),
    status: str | None = Query(default=None),
    provider: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> dict[str, list[dict[str, object]]]:
    _require_admin(authorization)
    stmt = select(TraceRecord)
    if team_id is not None:
        stmt = stmt.where(TraceRecord.team_id == team_id)
    if status:
        stmt = stmt.where(TraceRecord.status == status)
    if provider:
        stmt = stmt.where(TraceRecord.provider == provider)
    rows = (await session.scalars(stmt.order_by(desc(TraceRecord.created_at)).limit(limit))).all()
    return {
        "traces": [
            {
                "request_id": r.request_id,
                "team_id": str(r.team_id) if r.team_id else None,
                "route": r.route,
                "policy": r.policy,
                "requested_model": r.requested_model,
                "provider": r.provider,
                "model": r.model,
                "fallback_used": r.fallback_used,
                "retry_count": r.retry_count,
                "input_tokens": r.input_tokens,
                "output_tokens": r.output_tokens,
                "total_tokens": r.total_tokens,
                "reference_cost_inr": micro_inr_to_inr_str(r.reference_cost_micro_inr),
                "total_latency_ms": r.total_latency_ms,
                "ttft_ms": r.ttft_ms,
                "gateway_overhead_ms": r.gateway_overhead_ms,
                "cache_hit": r.cache_hit,
                "cache_match_type": r.cache_match_type,
                "prompt_version": r.prompt_version,
                "status_code": r.status_code,
                "status": r.status,
                "error_code": r.error_code,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]
    }


@router.get("/api/admin/traces/{request_id}")
async def get_trace_detail(
    request_id: str,
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> dict[str, object]:
    _require_admin(authorization)
    r = await session.scalar(select(TraceRecord).where(TraceRecord.request_id == request_id))
    if r is None:
        raise HTTPException(status_code=404, detail="Trace not found")
    return {
        "request_id": r.request_id,
        "team_id": str(r.team_id) if r.team_id else None,
        "route": r.route,
        "policy": r.policy,
        "requested_model": r.requested_model,
        "provider": r.provider,
        "model": r.model,
        "attempts": r.attempts,
        "retry_count": r.retry_count,
        "fallback_used": r.fallback_used,
        "input_tokens": r.input_tokens,
        "output_tokens": r.output_tokens,
        "total_tokens": r.total_tokens,
        "reference_cost_inr": micro_inr_to_inr_str(r.reference_cost_micro_inr),
        "actual_billed_cost_inr": micro_inr_to_inr_str(r.actual_billed_cost_micro_inr),
        "total_latency_ms": r.total_latency_ms,
        "ttft_ms": r.ttft_ms,
        "gateway_overhead_ms": r.gateway_overhead_ms,
        "cache_hit": r.cache_hit,
        "cache_match_type": r.cache_match_type,
        "guardrail_decisions": r.guardrail_decisions,
        "prompt_version": r.prompt_version,
        "status_code": r.status_code,
        "status": r.status,
        "error_code": r.error_code,
        "error_message": r.error_message,
        "created_at": r.created_at.isoformat() if r.created_at else None,
    }


@router.get("/api/admin/metrics/prometheus")
async def control_plane_prometheus(
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> PlainTextResponse:
    _require_admin(authorization)
    total = int((await session.scalar(select(func.count(TraceRecord.id)))) or 0)
    errors = int((await session.scalar(select(func.count(TraceRecord.id)).where(TraceRecord.status_code >= 400))) or 0)
    fallbacks = int((await session.scalar(select(func.count(TraceRecord.id)).where(TraceRecord.fallback_used.is_(True)))) or 0)
    data = {
        "tomato_requests_total": total,
        "tomato_errors_total": errors,
        "tomato_fallbacks_total": fallbacks,
    }
    return PlainTextResponse(format_prometheus_metrics(data), media_type="text/plain; version=0.0.4")
