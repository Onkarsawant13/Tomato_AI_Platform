import pytest
from sqlalchemy import select

from tomato_shared.models import ApiKey, RoutingPolicy, Team


@pytest.mark.asyncio
async def test_empty_eval_team_creates_one_team_and_one_hashed_key(clients):
    control, _, sessions = clients

    response = await control.post("/api/eval/team", json={})

    assert response.status_code == 200
    raw_key = response.json()["api_key"]
    assert raw_key.startswith("tm_live_")
    async with sessions() as session:
        teams = (await session.scalars(select(Team))).all()
        keys = (await session.scalars(select(ApiKey))).all()
        policies = (await session.scalars(select(RoutingPolicy))).all()
    assert len(teams) == len(keys) == len(policies) == 1
    assert keys[0].key_hash != raw_key
    assert len(keys[0].key_hash) == 64


@pytest.mark.asyncio
async def test_eval_team_accepts_optional_configuration(clients):
    control, _, sessions = clients
    response = await control.post(
        "/api/eval/team",
        json={"rpm": 60, "budget_inr": 100, "blocked_topics": ["medical advice"]},
    )

    assert response.status_code == 200
    async with sessions() as session:
        team = (await session.scalars(select(Team))).one()
    assert team.rpm_limit == 60
    assert team.budget_inr == 100
    assert team.blocked_topics == ["medical advice"]


@pytest.mark.asyncio
async def test_eval_providers_contract_is_exact(clients):
    control, _, _ = clients
    response = await control.get("/api/eval/providers")
    assert response.status_code == 200
    assert response.json() == {"providers": ["gemini", "groq"]}
