"""Security, isolation, demo provisioning, and Developer Portal API regression tests."""

import sys
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from control_plane_app import routes as cp_routes
from gateway_app.main import app as gateway_app
from provision_demo_team import DEMO_TEAM_NAME, ensure_hackathon_demo_team
from tomato_shared.models import ApiKey, Team, TraceRecord, UsageLedger
from tomato_shared.security import create_api_key


class FakeQuotaRedis:
    def __init__(self):
        self.counts = {}

    async def incr(self, key):
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    async def expire(self, key, ttl):
        return True

    async def ttl(self, key):
        return 3600


class FakeResilienceWithRedis:
    def __init__(self, redis):
        self.redis = redis

    async def snapshot(self, providers):
        return {
            p: {
                "availability": "unknown",
                "circuit_state": "CLOSED",
                "observed_latency_ms": None,
                "failure_count": 0,
                "fallback_count": 0,
            }
            for p in providers
        }


@pytest.mark.asyncio
async def test_idempotent_hackathon_demo_team_provisioning(clients):
    _, _, sessions = clients
    async with sessions() as session:
        t1, raw1, created1 = await ensure_hackathon_demo_team(session, "")
        assert created1 is True
        assert t1.name == DEMO_TEAM_NAME
        assert t1.rpm_limit == 5
        assert Decimal(str(t1.budget_inr)) == Decimal("2")
        assert t1.token_budget == 10_000
        assert raw1 and raw1.startswith("tm_live_")

        # Second call MUST NOT create a duplicate team or rotate the key.
        t2, raw2, created2 = await ensure_hackathon_demo_team(session, "")
        assert created2 is False
        assert t2.id == t1.id
        assert raw2 is None

        all_demo = (await session.scalars(select(Team).where(Team.name == DEMO_TEAM_NAME))).all()
        assert len(all_demo) == 1


@pytest.mark.asyncio
async def test_public_demo_key_rate_limits_and_expiry(clients, monkeypatch):
    control, gateway, sessions = clients
    fake_redis = FakeQuotaRedis()
    control.app.state.resilience if hasattr(control, "app") else None
    from control_plane_app.main import app as cp_app

    cp_app.state.resilience = FakeResilienceWithRedis(fake_redis)
    settings = type(
        "S",
        (),
        {
            "api_key_pepper": "",
            "demo_key_per_ip_hourly_limit": 2,
            "demo_key_global_daily_limit": 50,
            "demo_key_ttl_hours": 24,
            "demo_chat_per_ip_rpm": 2,
            "demo_chat_global_hourly_limit": 60,
            "demo_max_output_tokens": 256,
            "hackathon_demo_api_key": None,
            "enable_eval_hooks": False,
        },
    )()
    monkeypatch.setattr(cp_routes, "get_settings", lambda: settings)

    # Status endpoint leaks no secrets
    status = await control.get("/api/public/demo/status")
    assert status.status_code == 200
    assert status.json()["live_demo_enabled"] is False
    assert "api_key" not in status.text

    # Per-IP limit of 2 allows 2 self-service keys, blocks 3rd with 429
    r1 = await control.post("/api/public/demo/key", headers={"X-Forwarded-For": "203.0.113.10"})
    r2 = await control.post("/api/public/demo/key", headers={"X-Forwarded-For": "203.0.113.10"})
    r3 = await control.post("/api/public/demo/key", headers={"X-Forwarded-For": "203.0.113.10"})
    assert r1.status_code == 201 and r1.json()["rpm_limit"] == 5 and r1.json()["token_budget"] == 10_000
    assert r2.status_code == 201
    assert r3.status_code == 429

    # Demo chat returns 503 cleanly when server-side key not configured
    r_chat = await control.post("/api/public/demo/chat", json={"message": "hello"})
    assert r_chat.status_code == 503

    # Expired key is rejected by BOTH Developer Portal and Gateway!
    async with sessions() as session:
        raw_exp, hash_exp, prefix_exp = create_api_key("")
        team = Team(name="exp-team", rpm_limit=5, budget_inr=2)
        session.add(team)
        await session.flush()
        session.add(
            ApiKey(
                team_id=team.id,
                key_hash=hash_exp,
                key_prefix=prefix_exp,
                expires_at=datetime.now(timezone.utc) - timedelta(minutes=5),
            )
        )
        await session.commit()

    assert (await control.get("/api/team/me", headers={"Authorization": f"Bearer {raw_exp}"})).status_code == 401
    assert (
        await gateway.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {raw_exp}"},
            json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
        )
    ).status_code == 401


@pytest.mark.asyncio
async def test_developer_portal_strict_tenant_isolation_and_revoked_key_rejection(clients, monkeypatch):
    control, gateway, sessions = clients
    monkeypatch.setattr(
        cp_routes,
        "get_settings",
        lambda: type("S", (), {"api_key_pepper": "", "admin_api_key": "admin-secret", "budget_period": "monthly", "enable_eval_hooks": False})(),
    )

    key_a = (await control.post("/api/eval/team", json={"rpm": 10, "budget_inr": 5})).json()["api_key"]
    key_b = (await control.post("/api/eval/team", json={"rpm": 10, "budget_inr": 5})).json()["api_key"]

    me_a = (await control.get("/api/team/me", headers={"Authorization": f"Bearer {key_a}"})).json()
    me_b = (await control.get("/api/team/me", headers={"Authorization": f"Bearer {key_b}"})).json()
    assert me_a["team_id"] != me_b["team_id"]

    # Seed traces & ledger rows for both teams
    async with sessions() as session:
        session.add_all([
            TraceRecord(request_id="req-team-a", team_id=uuid.UUID(me_a["team_id"]), provider="groq", status="ok", status_code=200, total_latency_ms=100.0),
            TraceRecord(request_id="req-team-b", team_id=uuid.UUID(me_b["team_id"]), provider="gemini", status="ok", status_code=200, total_latency_ms=200.0),
            UsageLedger(idempotency_key="la-1", request_id="req-team-a", team_id=uuid.UUID(me_a["team_id"]), budget_period="2026-12", provider="groq", model="openai/gpt-oss-20b", usage_status="reported", reference_cost_micro_inr=1000, cost_basis="reference"),
            UsageLedger(idempotency_key="lb-1", request_id="req-team-b", team_id=uuid.UUID(me_b["team_id"]), budget_period="2026-12", provider="gemini", model="gemini-3.5-flash-lite", usage_status="reported", reference_cost_micro_inr=2000, cost_basis="reference"),
        ])
        await session.commit()

    # Team A sees ONLY its own traces & ledger (even if attempting to pass team_id query param!)
    tr_a = (await control.get(f"/api/team/traces?team_id={me_b['team_id']}", headers={"Authorization": f"Bearer {key_a}"})).json()["traces"]
    assert [t["request_id"] for t in tr_a] == ["req-team-a"]

    led_a = (await control.get("/api/team/usage-ledger", headers={"Authorization": f"Bearer {key_a}"})).json()["entries"]
    assert [e["request_id"] for e in led_a] == ["req-team-a"]

    # Team key CANNOT access admin endpoints
    assert (await control.get("/api/admin/teams", headers={"Authorization": f"Bearer {key_a}"})).status_code == 401
    assert (await control.get("/api/admin/traces", headers={"Authorization": f"Bearer {key_a}"})).status_code == 401

    # Revoked key is rejected on BOTH /api/team/me and /v1/chat/completions
    keys_a = (await control.get(f"/api/admin/teams/{me_a['team_id']}/api-keys", headers={"Authorization": "Bearer admin-secret"})).json()["api_keys"]
    await control.post(f"/api/admin/teams/{me_a['team_id']}/api-keys/{keys_a[0]['id']}/revoke", headers={"Authorization": "Bearer admin-secret"})
    assert (await control.get("/api/team/me", headers={"Authorization": f"Bearer {key_a}"})).status_code == 401
    assert (await gateway.post("/v1/chat/completions", headers={"Authorization": f"Bearer {key_a}"}, json={"messages": [{"role": "user", "content": "hi"}]})).status_code == 401


def test_frontend_sources_contain_no_hardcoded_secrets():
    src_dir = ROOT / "frontend" / "src"
    for ts_file in src_dir.glob("*.tsx"):
        content = ts_file.read_text(encoding="utf-8")
        assert "GEMINI_API_KEY" not in content
        assert "GROQ_API_KEY" not in content
        assert "tm_admin_" not in content
        assert "localStorage" not in content
