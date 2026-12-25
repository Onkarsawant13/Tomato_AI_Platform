import uuid

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from tomato_shared.db import get_session
from tomato_shared.models import ApiKey, RoutingPolicy, Team
from tomato_shared.schemas import EvalTeamRequest
from tomato_shared.security import create_api_key
from tomato_shared.settings import get_settings

router = APIRouter()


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
