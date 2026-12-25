"""Phase 5 tests: immutable prompt registry, strict templates, promotion/rollback, and eval worker."""

import sys
import uuid
from pathlib import Path

import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services" / "eval_worker"))
from eval_worker_app.runner import run_evaluation
from gateway_app.main import app as gateway_app
from tomato_shared.models import ApiKey, EvalCase, EvalDataset, Evaluation, EvaluationResult, Team
from tomato_shared.prompts import (
    PromptError,
    create_prompt_with_version,
    promote_prompt_version,
    render_template,
    validate_template_and_declared_variables,
)
from tomato_shared.security import hash_api_key


class ModelEchoProvider:
    def __init__(self, name, model, answer_fn):
        self.name = name
        self.model = model
        self.answer_fn = answer_fn
        self.received = []

    def supports_request(self, _req):
        return True

    async def complete(self, req):
        self.received.append(req)
        content = self.answer_fn(req)
        return {
            "id": f"cmpl-{uuid.uuid4().hex[:8]}",
            "object": "chat.completion",
            "model": self.model,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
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


async def _create_team(control, sessions):
    res = await control.post("/api/eval/team", json={})
    api_key = res.json()["api_key"]
    digest = hash_api_key(api_key, "")
    async with sessions() as session:
        key_row = await session.scalar(select(ApiKey).where(ApiKey.key_hash == digest))
        team = await session.get(Team, key_row.team_id)
    return api_key, team


def test_prompt_variable_validation_is_strict():
    assert validate_template_and_declared_variables("Hello {name}", "Ask {topic}", ["name", "topic"]) == ["name", "topic"]
    with pytest.raises(PromptError):
        validate_template_and_declared_variables("Hello {name}", None, ["other"])
    with pytest.raises(PromptError):
        validate_template_and_declared_variables("Hello {name!r}", None, ["name"])
    assert render_template("Hello {name}", {"name": "Asha"}, ["name"]) == "Hello Asha"
    with pytest.raises(PromptError):
        render_template("Hello {name}", {}, ["name"])
    with pytest.raises(PromptError):
        render_template("Hello {name}", {"name": "Asha", "extra": "x"}, ["name"])


@pytest.mark.asyncio
async def test_prompt_versions_promotion_rollback_and_eval_runner_via_gateway(clients, monkeypatch):
    control, gateway, sessions = clients
    api_key, team = await _create_team(control, sessions)
    monkeypatch.setattr(
        "control_plane_app.routes.get_settings",
        lambda: type("S", (), {"admin_api_key": "admin-secret", "api_key_pepper": ""})(),
    )
    admin_headers = {"Authorization": "Bearer admin-secret"}

    # Create immutable v1 and v2 via admin API
    r_v1 = await control.post(
        f"/api/admin/teams/{team.id}/prompts",
        headers=admin_headers,
        json={"slug": "classifier", "system_template": "V1 reply concisely for {brand}", "variables": ["brand"]},
    )
    assert r_v1.status_code == 200 and r_v1.json()["version"] == 1

    r_v2 = await control.post(
        f"/api/admin/teams/{team.id}/prompts",
        headers=admin_headers,
        json={"slug": "classifier", "system_template": "V2 respond REFUND_OK for {brand}", "variables": ["brand"]},
    )
    assert r_v2.status_code == 200 and r_v2.json()["version"] == 2 and r_v2.json()["active"] is True

    # Rollback to v1 without deploy/restart
    r_rb = await control.post(
        f"/api/admin/teams/{team.id}/prompts/classifier/promote",
        headers=admin_headers,
        json={"version": 1},
    )
    assert r_rb.status_code == 200 and r_rb.json()["active_version"] == 1

    # Mock providers: answer based on prompt version in system message
    def answer(req):
        sys_msg = req["messages"][0]["content"]
        return "REFUND_OK" if "V2" in sys_msg else "MAYBE"

    gemini = ModelEchoProvider("gemini", "gemini-3.5-flash-lite", answer)
    groq = ModelEchoProvider("groq", "openai/gpt-oss-20b", answer)
    gateway_app.state.providers = FakeRegistry([gemini, groq])

    # Create dataset + eval job comparing v1 vs v2 across Gemini and Groq
    ds_resp = await control.post(
        f"/api/admin/teams/{team.id}/eval-datasets",
        headers=admin_headers,
        json={
            "name": "refund-check",
            "cases": [{"input_text": "Damaged package", "expected_output": "REFUND_OK", "variables": {"brand": "Tomato"}}],
        },
    )
    assert ds_resp.status_code == 200
    ds_id = ds_resp.json()["id"]

    ev_resp = await control.post(
        f"/api/admin/teams/{team.id}/evaluations",
        headers=admin_headers,
        json={
            "dataset_id": ds_id,
            "prompt_versions": [
                {"prompt_slug": "classifier", "version": 1},
                {"prompt_slug": "classifier", "version": 2},
            ],
            "models": ["gemini-3.5-flash-lite", "openai/gpt-oss-20b"],
        },
    )
    assert ev_resp.status_code == 200
    ev_id = uuid.UUID(ev_resp.json()["id"])

    # Run eval worker directly against the gateway ASGI app
    async with httpx.AsyncClient(transport=ASGITransport(app=gateway_app), base_url="http://gateway") as gw_client:
        async with sessions() as session:
            finished = await run_evaluation(
                session, ev_id, gateway_base_url="http://gateway", api_key=api_key, http_client=gw_client
            )

    assert finished.status == "completed"
    assert finished.completed_cases == 4
    assert finished.summary["classifier@v1::gemini-3.5-flash-lite"]["accuracy"] == 0.0
    assert finished.summary["classifier@v2::gemini-3.5-flash-lite"]["accuracy"] == 1.0
    assert finished.summary["classifier@v2::openai/gpt-oss-20b"]["accuracy"] == 1.0
    assert finished.summary["classifier@v2::openai/gpt-oss-20b"]["reference_cost_inr"] is not None

    # Verify control plane detail endpoint returns full comparison results
    detail = await control.get(f"/api/admin/evaluations/{ev_id}", headers=admin_headers)
    assert detail.status_code == 200
    assert len(detail.json()["results"]) == 4


@pytest.mark.asyncio
async def test_eval_worker_flags_fallback_model_attribution_mismatch(clients):
    control, _, sessions = clients
    api_key, team = await _create_team(control, sessions)

    # Only Groq is available; requesting gemini will fall back to groq.
    groq = ModelEchoProvider("groq", "openai/gpt-oss-20b", lambda _r: "YES")
    gateway_app.state.providers = FakeRegistry([groq])

    async with sessions() as session:
        await create_prompt_with_version(
            session, team_id=team.id, slug="p", system_template="Answer YES", variables=[]
        )
        ds = EvalDataset(team_id=team.id, name="tiny")
        session.add(ds)
        await session.flush()
        session.add(EvalCase(dataset_id=ds.id, input_text="go", expected_output="YES"))
        ev = Evaluation(
            team_id=team.id,
            dataset_id=ds.id,
            status="queued",
            prompt_versions=[{"prompt_slug": "p", "version": 1}],
            models=["gemini-3.5-flash-lite"],
        )
        session.add(ev)
        await session.commit()
        ev_id = ev.id

    async with httpx.AsyncClient(transport=ASGITransport(app=gateway_app), base_url="http://gateway") as gw_client:
        async with sessions() as session:
            finished = await run_evaluation(
                session, ev_id, gateway_base_url="http://gateway", api_key=api_key, http_client=gw_client
            )

    summary = finished.summary["p@v1::gemini-3.5-flash-lite"]
    assert summary["attribution_mismatches"] == 1
    assert summary["attributed_cases"] == 0
    assert summary["accuracy"] is None
