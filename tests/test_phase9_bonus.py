"""Phase 9 bonus feature tests: MCP read-only analytics server, A/B routing, shadow safety, Hindi PII."""

import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services" / "mcp_server"))

from mcp_server_app import server as mcp_server
from tomato_shared.ab_routing import ABVariant, assign_ab_variant
from tomato_shared.db import get_session
from tomato_shared.guardrails import redact_text
from tomato_shared.models import ApiKey, Base, Team, TraceRecord, UsageLedger
from tomato_shared.security import create_api_key
from tomato_shared.shadow import sanitize_shadow_payload


def test_deterministic_ab_routing_assigns_consistently_and_respects_weights():
    variants = [ABVariant("gemini", 70), ABVariant("groq", 30)]
    first = assign_ab_variant(team_id="t1", route="chat", subject_key="user-42", variants=variants)
    second = assign_ab_variant(team_id="t1", route="chat", subject_key="user-42", variants=variants)
    assert first == second

    picks = [assign_ab_variant(team_id="t1", route="chat", subject_key=f"u-{i}", variants=variants).provider for i in range(1000)]
    gemini_share = picks.count("gemini") / 1000
    assert 0.62 <= gemini_share <= 0.78


def test_shadow_payload_strips_all_tools_and_streaming():
    original = {
        "model": "auto",
        "messages": [{"role": "user", "content": "hi"}],
        "tools": [{"type": "function", "function": {"name": "issue_refund"}}],
        "tool_choice": "required",
        "stream": True,
    }
    safe = sanitize_shadow_payload(original)
    assert "tools" not in safe
    assert "tool_choice" not in safe
    assert safe["stream"] is False
    # Original payload untouched
    assert "tools" in original


def test_hindi_devanagari_digit_pii_redaction():
    # Devanagari digits: ९८७६५४३२१० = 9876543210, २३४५ ६७८९ ०१२३ = 2345 6789 0123
    hindi_text = "मेरा फ़ोन नंबर +९१ ९८७६५ ४३२१० है और आधार २३४५ ६७८९ ०१२३ है।"
    redacted = redact_text(hindi_text, normalize_devanagari=True)
    assert "[PHONE]" in redacted
    assert "[AADHAAR]" in redacted
    assert "98765" not in redacted
    assert "2345" not in redacted


@pytest.mark.asyncio
async def test_mcp_server_auth_tenant_isolation_and_top_spending_teams(monkeypatch):
    engine = create_async_engine(
        "sqlite+aiosqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def override_session():
        async with sessions() as session:
            yield session

    monkeypatch.setattr(
        mcp_server,
        "get_settings",
        lambda: type("S", (), {"admin_api_key": "mcp-admin", "api_key_pepper": ""})(),
    )
    mcp_server.app.dependency_overrides[get_session] = override_session

    try:
        raw_a, hash_a, prefix_a = create_api_key("")
        async with sessions() as session:
            team_a = Team(name="search-team")
            team_b = Team(name="growth-team")
            session.add_all([team_a, team_b])
            await session.flush()
            session.add(ApiKey(team_id=team_a.id, key_hash=hash_a, key_prefix=prefix_a))
            yesterday = datetime.now(timezone.utc) - timedelta(hours=12)
            session.add_all([
                UsageLedger(
                    idempotency_key=f"u-{uuid.uuid4().hex}", request_id="r1", team_id=team_a.id,
                    budget_period="2026-12", provider="groq", model="openai/gpt-oss-20b",
                    input_tokens=100, output_tokens=50, total_tokens=150, usage_status="reported",
                    reference_cost_micro_inr=10_000, cost_basis="reference", created_at=yesterday,
                ),
                UsageLedger(
                    idempotency_key=f"u-{uuid.uuid4().hex}", request_id="r2", team_id=team_b.id,
                    budget_period="2026-12", provider="gemini", model="gemini-3.5-flash-lite",
                    input_tokens=500, output_tokens=300, total_tokens=800, usage_status="reported",
                    reference_cost_micro_inr=250_000, cost_basis="reference", created_at=yesterday,
                ),
            ])
            await session.commit()
            team_a_id, team_b_id = str(team_a.id), str(team_b.id)

        async with AsyncClient(transport=ASGITransport(app=mcp_server.app), base_url="http://mcp") as client:
            # 1. Unauthenticated denied
            assert (await client.get("/tools")).status_code == 401

            # 2. Tenant cannot query another team's spend or top-spending-teams
            tenant_hdr = {"Authorization": f"Bearer {raw_a}"}
            assert (await client.post("/tools/get_team_spend", headers=tenant_hdr, json={"arguments": {"team_id": team_b_id}})).status_code == 403
            assert (await client.post("/tools/get_top_spending_teams", headers=tenant_hdr, json={"arguments": {"days": 1}})).status_code == 403
            own_spend = await client.post("/tools/get_team_spend", headers=tenant_hdr, json={"arguments": {}})
            assert own_spend.status_code == 200
            assert own_spend.json()["reference_spend_inr"] == "0.010000"

            # 3. Admin answers "Which team spent the most yesterday?"
            admin_hdr = {"Authorization": "Bearer mcp-admin"}
            top = await client.post("/tools/get_top_spending_teams", headers=admin_hdr, json={"arguments": {"days": 1, "limit": 5}})
            assert top.status_code == 200
            teams = top.json()["teams"]
            assert teams[0]["team_name"] == "growth-team"
            assert teams[0]["reference_spend_inr"] == "0.250000"
    finally:
        mcp_server.app.dependency_overrides.clear()
        await engine.dispose()
