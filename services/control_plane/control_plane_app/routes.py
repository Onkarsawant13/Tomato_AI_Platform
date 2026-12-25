import uuid
import hmac

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tomato_shared.db import get_session
from tomato_shared.models import ApiKey, RoutingPolicy, Team
from tomato_shared.schemas import EvalTeamRequest, RoutingPolicyRequest
from tomato_shared.security import create_api_key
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
