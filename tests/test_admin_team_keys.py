"""Tests for admin team creation, API key listing/generation/revocation, and eval token_budget preservation."""

import pytest


@pytest.mark.asyncio
async def test_admin_team_creation_api_key_lifecycle_and_revocation(clients, monkeypatch):
    control, gateway, _ = clients
    monkeypatch.setattr(
        "control_plane_app.routes.get_settings",
        lambda: type("S", (), {"admin_api_key": "admin-secret", "api_key_pepper": ""})(),
    )
    ah = {"Authorization": "Bearer admin-secret"}

    # Unauthenticated denied
    assert (await control.post("/api/admin/teams", json={"name": "noauth"})).status_code == 401

    # Create named team with budgets + default strategy
    created = await control.post(
        "/api/admin/teams",
        headers=ah,
        json={
            "name": "checkout-team",
            "rpm_limit": 30,
            "budget_inr": "250.50",
            "token_budget": 100_000,
            "blocked_topics": ["gambling"],
            "default_strategy": "fastest",
        },
    )
    assert created.status_code == 201
    data = created.json()
    team_id = data["id"]
    first_key = data["api_key"]
    first_key_id = data["key_id"]
    assert first_key.startswith("tm_live_")
    assert data["token_budget"] == 100_000

    # Duplicate name returns 409 Conflict
    dup = await control.post("/api/admin/teams", headers=ah, json={"name": "checkout-team"})
    assert dup.status_code == 409

    # List teams includes real metadata & key counts
    listed = (await control.get("/api/admin/teams", headers=ah)).json()["teams"]
    row = next(t for t in listed if t["id"] == team_id)
    assert row["active_api_keys"] == 1
    assert row["revoked_api_keys"] == 0
    assert row["rpm_limit"] == 30

    # Generate second key for same team
    k2 = await control.post(f"/api/admin/teams/{team_id}/api-keys", headers=ah, json={})
    assert k2.status_code == 201
    second_key = k2.json()["api_key"]
    assert second_key != first_key

    # Key list exposes prefix only (never raw key or full hash!)
    keys_resp = (await control.get(f"/api/admin/teams/{team_id}/api-keys", headers=ah)).json()["api_keys"]
    assert len(keys_resp) == 2
    assert all("api_key" not in k and "key_hash" not in k for k in keys_resp)

    # Cross-team revocation returns 404
    other_team = (await control.post("/api/admin/teams", headers=ah, json={"name": "other-team"})).json()
    assert (await control.post(f"/api/admin/teams/{other_team['id']}/api-keys/{first_key_id}/revoke", headers=ah)).status_code == 404

    # Revoke first key -> gateway immediately rejects with 401
    rev = await control.post(f"/api/admin/teams/{team_id}/api-keys/{first_key_id}/revoke", headers=ah)
    assert rev.status_code == 200 and rev.json()["revoked"] is True

    gw_res = await gateway.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {first_key}"},
        json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert gw_res.status_code == 401


@pytest.mark.asyncio
async def test_eval_team_preserves_token_budget(clients):
    control, _, sessions = clients
    from sqlalchemy import select
    from tomato_shared.models import Team

    resp = await control.post("/api/eval/team", json={"rpm": 10, "budget_inr": 5, "token_budget": 12345})
    assert resp.status_code == 200
    async with sessions() as session:
        team = (await session.scalars(select(Team))).one()
        assert team.token_budget == 12345
