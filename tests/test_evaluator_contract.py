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


@pytest.mark.asyncio
async def test_admin_provider_health_requires_auth_and_reports_unobserved_values_truthfully(
    clients, monkeypatch
):
    control, _, _ = clients
    settings = type(
        "Settings",
        (),
        {
            "admin_api_key": "admin-secret",
            "gemini_api_key": "configured",
            "gemini_model": "gemini-3.5-flash-lite",
            "groq_api_key": "configured",
            "groq_model": "openai/gpt-oss-20b",
        },
    )()
    monkeypatch.setattr("control_plane_app.routes.get_settings", lambda: settings)

    denied = await control.get("/api/admin/providers/health")
    assert denied.status_code == 401

    response = await control.get(
        "/api/admin/providers/health",
        headers={"Authorization": "Bearer admin-secret"},
    )
    assert response.status_code == 200
    providers = response.json()["providers"]
    assert [item["name"] for item in providers] == ["gemini", "groq"]
    assert all(item["availability"] == "unknown" for item in providers)
    assert all(item["observed_latency_ms"] is None for item in providers)
    assert all(item["failure_count"] == 0 and item["fallback_count"] == 0 for item in providers)
