"""Regression tests for multi-team ephemeral eval keys and unprocessed trace stream backlog."""

import sys
import uuid
from pathlib import Path

import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import select

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services" / "eval_worker"))

from eval_worker_app.runner import run_evaluation
from gateway_app.main import app as gateway_app
from tomato_shared.models import ApiKey, EvalCase, EvalDataset, Evaluation, RoutingPolicy, Team
from tomato_shared.prompts import create_prompt_with_version
from tomato_shared.tracing import get_trace_stream_backlog


class PromptEchoProvider:
    def __init__(self, name, model):
        self.name = name
        self.model = model

    def supports_request(self, _req):
        return True

    async def complete(self, req):
        sys_msg = req["messages"][0]["content"]
        return {
            "id": f"ev-{uuid.uuid4().hex[:8]}",
            "object": "chat.completion",
            "model": self.model,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": sys_msg}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 6, "total_tokens": 18},
        }

    async def stream(self, _req):
        if False:
            yield {}


class FakeRegistry:
    def __init__(self, providers):
        self.providers = providers
        self.prices = {"gemini": (0.30, 2.50), "groq": (0.17, 0.36)}
        self.reference_price_sources = {"gemini": "src", "groq": "src"}

    def configured(self):
        return self.providers

    def order_by_configured_cost(self, candidates, _req=None):
        return list(candidates)


@pytest.mark.asyncio
async def test_eval_worker_uses_ephemeral_team_scoped_keys_and_revokes_after_run(clients):
    _, _, sessions = clients
    gateway_app.state.providers = FakeRegistry([
        PromptEchoProvider("gemini", "gemini-3.5-flash-lite"),
        PromptEchoProvider("groq", "openai/gpt-oss-20b"),
    ])

    async with sessions() as session:
        team_a = Team(name="QA-Alpha", rpm_limit=60, budget_inr=50)
        team_b = Team(name="QA-Beta", rpm_limit=60, budget_inr=50)
        session.add_all([team_a, team_b])
        await session.flush()
        session.add_all([
            RoutingPolicy(team_id=team_a.id, route="default", strategy="cheapest"),
            RoutingPolicy(team_id=team_b.id, route="default", strategy="cheapest"),
        ])
        await session.commit()

        # Identical prompt slug on TWO different teams with distinct contents!
        await create_prompt_with_version(
            session, team_id=team_a.id, slug="qa-audit", system_template="ALPHA_V1", variables=[]
        )
        await create_prompt_with_version(
            session, team_id=team_a.id, slug="qa-audit", system_template="ALPHA_V2", variables=[]
        )
        await create_prompt_with_version(
            session, team_id=team_b.id, slug="qa-audit", system_template="BETA_V1", variables=[]
        )

        ds_a = EvalDataset(team_id=team_a.id, name="qa-alpha-smoke")
        ds_b = EvalDataset(team_id=team_b.id, name="qa-beta-smoke")
        session.add_all([ds_a, ds_b])
        await session.flush()
        session.add(EvalCase(dataset_id=ds_a.id, input_text="go", expected_output="ALPHA_V2"))
        session.add(EvalCase(dataset_id=ds_b.id, input_text="go", expected_output="BETA_V1"))

        ev_a = Evaluation(
            team_id=team_a.id,
            dataset_id=ds_a.id,
            status="queued",
            prompt_versions=[{"prompt_slug": "qa-audit", "version": 1}, {"prompt_slug": "qa-audit", "version": 2}],
            models=["gemini-3.5-flash-lite", "openai/gpt-oss-20b"],
        )
        ev_b = Evaluation(
            team_id=team_b.id,
            dataset_id=ds_b.id,
            status="queued",
            prompt_versions=[{"prompt_slug": "qa-audit", "version": 1}],
            models=["gemini-3.5-flash-lite"],
        )
        session.add_all([ev_a, ev_b])
        await session.commit()
        ev_a_id, ev_b_id, team_a_id, team_b_id = ev_a.id, ev_b.id, team_a.id, team_b.id

    async with httpx.AsyncClient(transport=ASGITransport(app=gateway_app), base_url="http://gateway") as gw_client:
        async with sessions() as session:
            done_a = await run_evaluation(session, ev_a_id, gateway_base_url="http://gateway", api_key=None, http_client=gw_client)
            done_b = await run_evaluation(session, ev_b_id, gateway_base_url="http://gateway", api_key=None, http_client=gw_client)

    assert done_a.status == "completed" and done_a.completed_cases == 4
    assert done_a.summary["qa-audit@v1::gemini-3.5-flash-lite"]["accuracy"] == 0.0
    assert done_a.summary["qa-audit@v2::gemini-3.5-flash-lite"]["accuracy"] == 1.0
    assert done_a.summary["qa-audit@v2::openai/gpt-oss-20b"]["accuracy"] == 1.0
    assert done_a.summary["qa-audit@v2::openai/gpt-oss-20b"]["failures"] == 0

    assert done_b.status == "completed" and done_b.completed_cases == 1
    assert done_b.summary["qa-audit@v1::gemini-3.5-flash-lite"]["accuracy"] == 1.0

    # Ephemeral keys must be immediately revoked after each run!
    async with sessions() as session:
        eval_keys = (
            await session.scalars(select(ApiKey).where(ApiKey.key_prefix.like("tm_eval_%")))
        ).all()
        assert len(eval_keys) == 2
        assert all(k.revoked is True for k in eval_keys)
        assert {k.team_id for k in eval_keys} == {team_a_id, team_b_id}


@pytest.mark.asyncio
async def test_trace_stream_backlog_measures_unprocessed_not_retained_length():
    class FakeRedis:
        def __init__(self, retained, dlq, groups):
            self.retained = retained
            self.dlq = dlq
            self.groups = groups

        async def xlen(self, key):
            return self.dlq if "dlq" in key else self.retained

        async def xinfo_groups(self, _key):
            return self.groups

    # 50 retained messages, all processed & ACK'd -> backlog MUST be 0 (not 50!)
    drained = FakeRedis(50, 0, [{"name": "tomato-trace-workers", "pending": 0, "lag": 0}])
    info_drained = await get_trace_stream_backlog(drained)
    assert info_drained == {"backlog": 0, "lag": 0, "pending": 0, "retained": 50, "dlq_length": 0}

    # 50 retained, 3 undelivered lag + 2 pending ACK -> backlog MUST be 5!
    busy = FakeRedis(50, 1, [{"name": "tomato-trace-workers", "pending": 2, "lag": 3}])
    info_busy = await get_trace_stream_backlog(busy)
    assert info_busy == {"backlog": 5, "lag": 3, "pending": 2, "retained": 50, "dlq_length": 1}
