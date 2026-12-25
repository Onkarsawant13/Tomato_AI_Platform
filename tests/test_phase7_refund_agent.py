"""Phase 7 tests: LangGraph refund agent workflow, ownership, eligibility, confirmation, and idempotency."""

import json
import sys
from pathlib import Path

import httpx
import pytest
from httpx import ASGITransport

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services" / "refund_agent"))

from gateway_app.main import app as gateway_app
from refund_agent_app.agent import run_refund_agent
from refund_agent_app.tools import (
    check_refund_eligibility,
    get_order_details,
    get_refund_status,
    issue_refund,
    seed_mock_orders,
)


class ScriptedToolProvider:
    """Simulates tool-calling LLM responses served through Tomato Gateway."""

    def __init__(self, script):
        self.name = "groq"
        self.model = "openai/gpt-oss-20b"
        self.script = list(script)
        self.calls = 0

    def supports_request(self, _req):
        return True

    async def complete(self, _req):
        self.calls += 1
        msg = self.script.pop(0)
        return {
            "id": f"agent-turn-{self.calls}",
            "object": "chat.completion",
            "model": self.model,
            "choices": [{"index": 0, "message": msg, "finish_reason": "tool_calls" if msg.get("tool_calls") else "stop"}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
        }

    async def stream(self, _req):
        if False:
            yield {}


class FakeRegistry:
    def __init__(self, providers):
        self.providers = providers
        self.prices = {"groq": (0.17, 0.36)}
        self.reference_price_sources = {"groq": "src"}

    def configured(self):
        return self.providers

    def order_by_configured_cost(self, candidates, _req=None):
        return list(candidates)


def test_refund_agent_has_no_direct_provider_credentials():
    agent_dir = ROOT / "services" / "refund_agent" / "refund_agent_app"
    for py_file in agent_dir.glob("*.py"):
        src = py_file.read_text(encoding="utf-8")
        assert "GEMINI_API_KEY" not in src
        assert "GROQ_API_KEY" not in src
        assert "generativelanguage.googleapis.com" not in src
        assert "api.groq.com" not in src


@pytest.mark.asyncio
async def test_refund_tools_enforce_ownership_eligibility_confirmation_and_idempotency(clients):
    _, _, sessions = clients
    async with sessions() as session:
        await seed_mock_orders(session)

        # Ownership check
        denied = await get_order_details(session, order_code="ORD-2001", customer_id="cust_asha")
        assert denied["error"] == "forbidden"

        # Expired order
        expired = await check_refund_eligibility(
            session, order_code="ORD-1003", customer_id="cust_asha", reason="cold"
        )
        assert expired["eligible"] is False
        assert expired["reason"] == "refund_window_expired"

        # Confirmation required before refund creation
        unconfirmed = await issue_refund(
            session,
            order_code="ORD-1001",
            customer_id="cust_asha",
            reason="damaged container",
            idempotency_key="idem-1001",
            confirmed=False,
        )
        assert unconfirmed["status"] == "confirmation_required"

        # Valid confirmed refund + idempotent replay
        first = await issue_refund(
            session,
            order_code="ORD-1001",
            customer_id="cust_asha",
            reason="damaged container",
            idempotency_key="idem-1001",
            confirmed=True,
        )
        assert first["status"] == "processed" and first["idempotent_replay"] is False
        replay = await issue_refund(
            session,
            order_code="ORD-1001",
            customer_id="cust_asha",
            reason="damaged container",
            idempotency_key="idem-1001",
            confirmed=True,
        )
        assert replay["refund_id"] == first["refund_id"] and replay["idempotent_replay"] is True

        status = await get_refund_status(session, order_code="ORD-1001", customer_id="cust_asha")
        assert status["status"] == "processed"


@pytest.mark.asyncio
async def test_langgraph_agent_full_damaged_order_flow_exclusively_via_gateway(clients):
    control, _, sessions = clients
    api_key = (await control.post("/api/eval/team", json={})).json()["api_key"]
    async with sessions() as session:
        await seed_mock_orders(session)

    # Turn 1: agent fetches order + checks eligibility
    # Turn 2: agent tries issue_refund WITH confirmed=True, but user has NOT confirmed -> blocked!
    # Turn 3: final response asking for confirmation
    provider = ScriptedToolProvider([
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "get_order_details", "arguments": json.dumps({"order_code": "ORD-1001"})}},
                {"id": "c2", "type": "function", "function": {"name": "check_refund_eligibility", "arguments": json.dumps({"order_code": "ORD-1001", "reason": "damaged"})}},
            ],
        },
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {"id": "c3", "type": "function", "function": {"name": "issue_refund", "arguments": json.dumps({"order_code": "ORD-1001", "reason": "damaged", "idempotency_key": "k-1001", "confirmed": True})}},
            ],
        },
        {
            "role": "assistant",
            "content": "Order ORD-1001 is eligible for a 450.000000 INR refund. Please confirm to proceed.",
        },
    ])
    gateway_app.state.providers = FakeRegistry([provider])

    async with httpx.AsyncClient(transport=ASGITransport(app=gateway_app), base_url="http://gateway") as gw_client:
        async with sessions() as session:
            unconfirmed_run = await run_refund_agent(
                session=session,
                http_client=gw_client,
                gateway_base_url="http://gateway",
                gateway_api_key=api_key,
                customer_id="cust_asha",
                user_message="My order ORD-1001 is damaged.",
                explicit_confirmed=False,
            )

    assert len(unconfirmed_run["gateway_request_ids"]) == 3
    assert unconfirmed_run["tool_executions"][2]["result"]["status"] == "confirmation_required"

    # Second run WITH explicit confirmation completes the refund and checks status
    provider2 = ScriptedToolProvider([
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {"id": "c4", "type": "function", "function": {"name": "issue_refund", "arguments": json.dumps({"order_code": "ORD-1001", "reason": "damaged", "idempotency_key": "k-1001", "confirmed": True})}},
                {"id": "c5", "type": "function", "function": {"name": "get_refund_status", "arguments": json.dumps({"order_code": "ORD-1001"})}},
            ],
        },
        {
            "role": "assistant",
            "content": "Your refund of 450 INR for ORD-1001 is processed.",
        },
    ])
    gateway_app.state.providers = FakeRegistry([provider2])

    async with httpx.AsyncClient(transport=ASGITransport(app=gateway_app), base_url="http://gateway") as gw_client:
        async with sessions() as session:
            confirmed_run = await run_refund_agent(
                session=session,
                http_client=gw_client,
                gateway_base_url="http://gateway",
                gateway_api_key=api_key,
                customer_id="cust_asha",
                user_message="Yes, I confirm the refund for ORD-1001.",
                explicit_confirmed=True,
            )

    assert confirmed_run["tool_executions"][0]["result"]["status"] == "processed"
    assert confirmed_run["tool_executions"][1]["result"]["status"] == "processed"
    assert len(confirmed_run["gateway_request_ids"]) == 2
