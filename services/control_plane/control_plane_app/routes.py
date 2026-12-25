import hmac
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from redis.exceptions import RedisError
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from tomato_shared.budgets import current_budget_period, inr_to_micro_inr, micro_inr_to_inr_str
from tomato_shared.db import get_session
from tomato_shared.models import ApiKey, PolicyViolation, RoutingPolicy, Team, UsageLedger
from tomato_shared.schemas import EvalTeamRequest, GovernanceUpdateRequest, RoutingPolicyRequest
from tomato_shared.security import create_api_key
from tomato_shared.semantic_cache import get_cache_analytics
from tomato_shared.settings import get_settings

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
) -> dict[str, list[dict[str, str]]]:
    _require_admin(authorization)
    teams = await session.scalars(select(Team).order_by(Team.name))
    return {"teams": [{"id": str(team.id), "name": team.name} for team in teams]}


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
