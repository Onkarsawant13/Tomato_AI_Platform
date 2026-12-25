"""Comprehensive Phase 3 tests: RPM, budgets, reconciliation, guardrails, and JSON schema validation."""

import asyncio
import json
import uuid
from decimal import Decimal

import pytest
from redis.exceptions import RedisError
from sqlalchemy import select

from gateway_app.main import app as gateway_app
from gateway_app import routes as gateway_routes
from tomato_shared.budgets import (
    BudgetReservationHandle,
    compute_reference_cost_micro_inr,
    extract_reported_usage,
    inr_to_micro_inr,
    micro_inr_to_inr_str,
    persist_reservation,
    reconcile_reservation_and_ledger,
)
from tomato_shared.guardrails import find_blocked_topic, redact_chat_payload, redact_text
from tomato_shared.json_validation import (
    SchemaError,
    extract_response_format_schema,
    validate_json_output,
)
from tomato_shared.models import ApiKey, PolicyViolation, Team, UsageLedger, UsageReservation
from tomato_shared.providers.base import ProviderError
from tomato_shared.settings import get_settings


class FakeProvider:
    def __init__(self, name="groq", model="openai/gpt-oss-20b", responses=None, stream_chunks=None, error=None):
        self.name = name
        self.model = model
        self.responses = list(responses) if responses is not None else []
        self.stream_chunks = stream_chunks
        self.error = error
        self.calls = 0
        self.received = []

    def supports_request(self, _request):
        return True

    async def complete(self, request):
        self.calls += 1
        self.received.append(request)
        if self.error:
            raise self.error
        if self.responses:
            item = self.responses.pop(0)
            if isinstance(item, Exception):
                raise item
            return item
        return {
            "id": f"cmpl-{self.calls}",
            "object": "chat.completion",
            "model": self.model,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        }

    async def stream(self, request):
        self.calls += 1
        self.received.append(request)
        if self.error:
            raise self.error
        for chunk in self.stream_chunks or []:
            yield chunk


class FakeRegistry:
    def __init__(self, providers, prices=None):
        self.providers = providers
        self.prices = prices or {"gemini": (0.30, 2.50), "groq": (0.17, 0.36)}
        self.reference_price_sources = {
            "gemini": "https://aistudio.google.com/docs/models/gemini-3.5-flash-lite",
            "groq": "https://console.groq.com/docs/model/openai/gpt-oss-20b",
        }

    def configured(self):
        return self.providers

    def order_by_configured_cost(self, candidates, _request=None):
        return list(candidates)


async def _create_team_key(control, sessions, **body):
    res = await control.post("/api/eval/team", json=body)
    assert res.status_code == 200
    api_key = res.json()["api_key"]
    async with sessions() as session:
        team = (await session.scalars(select(Team).order_by(Team.created_at.desc()))).first()
    return api_key, team


# --- Monetary & Usage Unit Tests ---


def test_decimal_micro_inr_cost_computation_no_float_drift():
    cost_ceil = compute_reference_cost_micro_inr(
        1000, 500, "0.30", "2.50", Decimal("84.0"), round_up=True
    )
    # USD = (1000*0.30 + 500*2.50) / 1e6 = 1550 / 1e6 = 0.00155
    # INR = 0.00155 * 84 = 0.1302 -> 130200 micro_inr
    assert cost_ceil == 130_200
    assert micro_inr_to_inr_str(cost_ceil) == "0.130200"
    assert inr_to_micro_inr(Decimal("0")) == 0
    assert inr_to_micro_inr(None) is None


def test_extract_reported_usage_preserves_total_without_double_counting_reasoning():
    p, c, t, raw = extract_reported_usage({
        "usage": {
            "prompt_tokens": 100,
            "completion_tokens": 80,
            "total_tokens": 180,
            "completion_tokens_details": {"reasoning_tokens": 50},
        }
    })
    assert (p, c, t) == (100, 80, 180)
    assert raw["completion_tokens_details"]["reasoning_tokens"] == 50

    assert extract_reported_usage({}) == (None, None, None, {})
    assert extract_reported_usage({"usage": {"prompt_tokens": 5}}) == (None, None, None, {"prompt_tokens": 5})


# --- RPM Rate Limiting & Zero Preservation ---


@pytest.mark.asyncio
async def test_rpm_exhaustion_returns_429_retry_after_and_isolates_teams(clients):
    control, gateway, sessions = clients
    key_a, _ = await _create_team_key(control, sessions, rpm=2)
    key_b, _ = await _create_team_key(control, sessions, rpm=2)
    provider = FakeProvider("groq")
    gateway_app.state.providers = FakeRegistry([provider])

    r1 = await gateway.post("/v1/chat/completions", headers={"Authorization": f"Bearer {key_a}"}, json={"messages": [{"role": "user", "content": "1"}]})
    r2 = await gateway.post("/v1/chat/completions", headers={"Authorization": f"Bearer {key_a}"}, json={"messages": [{"role": "user", "content": "2"}]})
    r3 = await gateway.post("/v1/chat/completions", headers={"Authorization": f"Bearer {key_a}"}, json={"messages": [{"role": "user", "content": "3"}]})
    rb = await gateway.post("/v1/chat/completions", headers={"Authorization": f"Bearer {key_b}"}, json={"messages": [{"role": "user", "content": "b"}]})

    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r3.status_code == 429
    assert r3.json()["error"]["code"] == "rate_limit_exceeded"
    assert int(r3.headers["Retry-After"]) >= 1
    assert rb.status_code == 200


@pytest.mark.asyncio
async def test_rpm_counts_client_request_once_not_retries(clients, monkeypatch):
    control, gateway, sessions = clients
    key, _ = await _create_team_key(control, sessions, rpm=1)
    settings = get_settings()
    monkeypatch.setattr(settings, "provider_max_retries", 2)
    monkeypatch.setattr(settings, "retry_backoff_base_seconds", 0.0)
    monkeypatch.setattr(settings, "retry_backoff_max_seconds", 0.0)
    monkeypatch.setattr(gateway_routes, "get_settings", lambda: settings)

    provider = FakeProvider("groq", responses=[
        ProviderError("groq", "transient 503", 503),
        {
            "id": "ok-after-retry",
            "object": "chat.completion",
            "model": "openai/gpt-oss-20b",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "recovered"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
        },
    ])
    gateway_app.state.providers = FakeRegistry([provider])

    r = await gateway.post("/v1/chat/completions", headers={"Authorization": f"Bearer {key}"}, json={"messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 200
    assert provider.calls == 2

    async with sessions() as session:
        entries = (await session.scalars(select(UsageLedger).order_by(UsageLedger.created_at))).all()
    assert len(entries) == 2
    assert {e.attempt_type for e in entries} == {"primary", "retry"}


@pytest.mark.asyncio
async def test_zero_budget_and_zero_rpm_are_preserved(clients):
    control, gateway, sessions = clients
    key_zero_budget, _ = await _create_team_key(control, sessions, budget_inr=0)
    key_zero_rpm, _ = await _create_team_key(control, sessions, rpm=0)
    provider = FakeProvider("groq")
    gateway_app.state.providers = FakeRegistry([provider])

    rb = await gateway.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {key_zero_budget}"},
        json={"messages": [{"role": "user", "content": "hi"}]},
    )
    assert rb.status_code == 429
    assert rb.json()["error"]["code"] == "insufficient_quota"

    rr = await gateway.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {key_zero_rpm}"},
        json={"messages": [{"role": "user", "content": "hi"}]},
    )
    assert rr.status_code == 429
    assert rr.json()["error"]["code"] == "rate_limit_exceeded"
    assert provider.calls == 0


@pytest.mark.asyncio
async def test_redis_unavailable_fails_closed_for_rate_limit(clients):
    control, gateway, sessions = clients
    key, _ = await _create_team_key(control, sessions, rpm=10)
    provider = FakeProvider("groq")
    gateway_app.state.providers = FakeRegistry([provider])

    class DownLimiter:
        async def check_rpm(self, *_args):
            raise RedisError("redis down")

    gateway_app.state.budget_limiter = DownLimiter()
    res = await gateway.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json={"messages": [{"role": "user", "content": "hi"}]},
    )
    assert res.status_code == 503
    assert res.json()["error"]["code"] == "rate_limit_unavailable"
    assert provider.calls == 0


# --- Concurrent Budgets, Reconciliation, Idempotency & Missing Usage ---


@pytest.mark.asyncio
async def test_concurrent_budget_reservations_prevent_overspend(clients):
    control, _, sessions = clients
    _, team = await _create_team_key(control, sessions, budget_inr=0.005)
    limiter = gateway_app.state.budget_limiter
    budget_micro = inr_to_micro_inr(Decimal("0.005"))  # 5000 micro-INR

    # Five concurrent requests each reserving 3000 micro-INR: exactly 1 must succeed.
    results = await asyncio.gather(*(
        limiter.reserve(
            team_id=team.id,
            period="2026-12",
            reserve_micro_inr=3000,
            reserve_tokens=100,
            budget_micro_inr=budget_micro,
            token_budget=None,
        )
        for _ in range(5)
    ))
    allowed = [ok for ok, _ in results]
    assert allowed.count(True) == 1
    assert allowed.count(False) == 4
    snap = await limiter.snapshot(team.id, "2026-12")
    assert snap["reserved_micro_inr"] == 3000


@pytest.mark.asyncio
async def test_reconciliation_idempotency_and_missing_usage_conservative_hold(clients):
    control, gateway, sessions = clients
    _, team = await _create_team_key(control, sessions, budget_inr=10)
    limiter = gateway_app.state.budget_limiter
    handle = BudgetReservationHandle(
        idempotency_key=f"idem-{uuid.uuid4().hex}",
        request_id="req-1",
        team_id=team.id,
        budget_period="2026-12",
        reserved_input_tokens=100,
        reserved_output_tokens=200,
        reserved_micro_inr=5000,
        provider="groq",
        model="openai/gpt-oss-20b",
        attempt_type="primary",
    )
    await limiter.reserve(
        team_id=team.id,
        period="2026-12",
        reserve_micro_inr=5000,
        reserve_tokens=300,
        budget_micro_inr=10_000_000,
        token_budget=None,
    )
    async with sessions() as session:
        await persist_reservation(session, handle)
        await reconcile_reservation_and_ledger(
            session,
            limiter,
            handle,
            api_key_id=None,
            usage_status="reported",
            input_tokens=50,
            output_tokens=20,
            total_tokens=70,
            reference_cost_micro_inr=1200,
            cost_basis="reference",
        )
        # Second reconciliation with same idempotency key must be a no-op.
        await reconcile_reservation_and_ledger(
            session,
            limiter,
            handle,
            api_key_id=None,
            usage_status="reported",
            input_tokens=999,
            output_tokens=999,
            total_tokens=1998,
            reference_cost_micro_inr=99999,
            cost_basis="reference",
        )
        ledgers = (await session.scalars(select(UsageLedger).where(UsageLedger.idempotency_key == handle.idempotency_key))).all()
        assert len(ledgers) == 1
        assert ledgers[0].reference_cost_micro_inr == 1200
        assert ledgers[0].actual_billed_cost_micro_inr is None

    snap = await limiter.snapshot(team.id, "2026-12")
    assert snap["reserved_micro_inr"] == 0
    assert snap["spent_micro_inr"] == 1200

    # Missing usage stream holds reservation conservatively and records NULL tokens.
    handle_missing = BudgetReservationHandle(
        idempotency_key=f"idem-miss-{uuid.uuid4().hex}",
        request_id="req-2",
        team_id=team.id,
        budget_period="2026-12",
        reserved_input_tokens=50,
        reserved_output_tokens=100,
        reserved_micro_inr=3000,
        provider="groq",
        model="openai/gpt-oss-20b",
        attempt_type="primary",
    )
    await limiter.reserve(
        team_id=team.id,
        period="2026-12",
        reserve_micro_inr=3000,
        reserve_tokens=150,
        budget_micro_inr=10_000_000,
        token_budget=None,
    )
    async with sessions() as session:
        await persist_reservation(session, handle_missing)
        await reconcile_reservation_and_ledger(
            session,
            limiter,
            handle_missing,
            api_key_id=None,
            usage_status="missing",
            cost_basis="unknown",
        )
        ledger = await session.scalar(select(UsageLedger).where(UsageLedger.idempotency_key == handle_missing.idempotency_key))
        assert ledger.input_tokens is None
        assert ledger.output_tokens is None
        assert ledger.total_tokens is None
        assert ledger.cost_basis == "unknown"

    snap2 = await limiter.snapshot(team.id, "2026-12")
    assert snap2["conservative_hold_micro_inr"] == 3000
    assert snap2["reserved_micro_inr"] == 0


@pytest.mark.asyncio
async def test_stream_without_usage_holds_reservation_and_records_missing_tokens(clients):
    control, gateway, sessions = clients
    key, _ = await _create_team_key(control, sessions, budget_inr=10)
    provider = FakeProvider(
        "groq",
        stream_chunks=[
            {"choices": [{"index": 0, "delta": {"content": "hello"}, "finish_reason": None}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
        ],
    )
    gateway_app.state.providers = FakeRegistry([provider])

    res = await gateway.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json={"stream": True, "messages": [{"role": "user", "content": "hi"}]},
    )
    assert res.status_code == 200
    assert "data: [DONE]" in res.text

    async with sessions() as session:
        entry = (await session.scalars(select(UsageLedger))).one()
        assert entry.usage_status == "missing"
        assert entry.input_tokens is None
        assert entry.output_tokens is None
        assert entry.cost_basis == "unknown"


# --- Guardrails: PII Redaction & Blocked Topics ---


def test_pii_redaction_covers_all_required_patterns_and_tool_payloads():
    payload = {
        "messages": [
            {
                "role": "user",
                "content": (
                    "Call me at +91 98765 43210 or 9876543210, email ravi.kumar@example.in, "
                    "Aadhaar 2345 6789 0123 and PAN ABCDE1234F."
                ),
            },
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {
                            "name": "save_profile",
                            "arguments": json.dumps({"email": "x@y.com", "pan": "PQRSX9876Z", "ok": True}),
                        },
                    }
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "call_1",
                "content": "Stored contact 09123456789 and 4567-8901-2345",
            },
        ]
    }
    redacted, stats = redact_chat_payload(payload)
    user_text = redacted["messages"][0]["content"]
    assert "[PHONE]" in user_text
    assert "[EMAIL]" in user_text
    assert "[AADHAAR]" in user_text
    assert "[PAN]" in user_text
    assert "9876543210" not in user_text
    assert "ravi.kumar@example.in" not in user_text
    assert "2345 6789 0123" not in user_text
    assert "ABCDE1234F" not in user_text

    parsed_args = json.loads(redacted["messages"][1]["tool_calls"][0]["function"]["arguments"])
    assert parsed_args == {"email": "[EMAIL]", "pan": "[PAN]", "ok": True}

    tool_text = redacted["messages"][2]["content"]
    assert "[PHONE]" in tool_text
    assert "[AADHAAR]" in tool_text
    assert stats.counts["email"] == 2
    assert stats.counts["pan"] == 2
    assert stats.counts["aadhaar"] == 2
    assert stats.counts["phone"] >= 2


def test_blocked_topics_unicode_casefold_and_word_boundaries():
    assert find_blocked_topic(
        [{"role": "user", "content": "Tell me about \uff2d\uff45\uff44\uff49\uff43\uff41\uff4c advice please"}],
        ["medical advice"],
    ) == "medical advice"
    # Word boundary prevents false substring hit ("art" inside "smart").
    assert find_blocked_topic(
        [{"role": "user", "content": "This is a smart solution"}],
        ["art"],
    ) is None
    assert find_blocked_topic(
        [{"role": "user", "content": "Show me your art!"}],
        ["art"],
    ) == "art"


@pytest.mark.asyncio
async def test_blocked_topic_rejected_before_provider_and_records_violation(clients):
    control, gateway, sessions = clients
    key, team = await _create_team_key(control, sessions, blocked_topics=["crypto tips"])
    provider = FakeProvider("groq")
    gateway_app.state.providers = FakeRegistry([provider])

    res = await gateway.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json={"messages": [{"role": "user", "content": "Give me Crypto Tips now"}]},
    )
    assert res.status_code == 400
    assert res.json()["error"]["code"] == "content_policy_violation"
    assert provider.calls == 0

    async with sessions() as session:
        violation = (await session.scalars(select(PolicyViolation))).one()
        assert violation.team_id == team.id
        assert violation.violation_type == "blocked_topic"


# --- JSON Schema Output Validation & Repair ---


def test_client_schema_validation_rejects_remote_refs_and_deep_nesting():
    with pytest.raises(SchemaError) as exc:
        extract_response_format_schema({
            "type": "json_schema",
            "json_schema": {"name": "bad", "schema": {"$ref": "https://evil.example/schema.json"}},
        })
    assert exc.value.code == "remote_schema_forbidden"

    deep = {"type": "object"}
    node = deep
    for _ in range(12):
        child = {"type": "object"}
        node["properties"] = {"a": child}
        node = child
    with pytest.raises(SchemaError):
        extract_response_format_schema({
            "type": "json_schema",
            "json_schema": {"name": "deep", "schema": deep},
        })

    ok, text, err = validate_json_output('```json\n{"a": 1}\n```', "json_schema", {
        "type": "object",
        "properties": {"a": {"type": "integer"}},
        "required": ["a"],
    })
    assert ok and text == '{"a":1}' and err is None


@pytest.mark.asyncio
async def test_json_schema_valid_one_repair_and_failed_repair(clients):
    control, gateway, sessions = clients
    key, _ = await _create_team_key(control, sessions, budget_inr=10)
    fmt = {
        "type": "json_schema",
        "json_schema": {
            "name": "order_summary",
            "schema": {
                "type": "object",
                "properties": {"status": {"type": "string"}, "amount": {"type": "number"}},
                "required": ["status", "amount"],
                "additionalProperties": False,
            },
        },
    }

    # 1. Valid on first attempt
    p1 = FakeProvider("groq", responses=[{
        "id": "ok-1",
        "object": "chat.completion",
        "model": "openai/gpt-oss-20b",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": '{"status":"ok","amount":42}'}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
    }])
    gateway_app.state.providers = FakeRegistry([p1])
    r1 = await gateway.post("/v1/chat/completions", headers={"Authorization": f"Bearer {key}"}, json={"messages": [{"role": "user", "content": "s"}], "response_format": fmt})
    assert r1.status_code == 200
    assert json.loads(r1.json()["choices"][0]["message"]["content"]) == {"status": "ok", "amount": 42}
    assert p1.calls == 1

    # 2. Invalid then repaired in ONE round (repair billed separately as schema_repair)
    p2 = FakeProvider("groq", responses=[
        {
            "id": "bad-1",
            "object": "chat.completion",
            "model": "openai/gpt-oss-20b",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "not json"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        },
        {
            "id": "repaired-1",
            "object": "chat.completion",
            "model": "openai/gpt-oss-20b",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": '{"status":"fixed","amount":10}'}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 8, "total_tokens": 28},
        },
    ])
    gateway_app.state.providers = FakeRegistry([p2])
    r2 = await gateway.post("/v1/chat/completions", headers={"Authorization": f"Bearer {key}"}, json={"messages": [{"role": "user", "content": "s"}], "response_format": fmt})
    assert r2.status_code == 200
    assert p2.calls == 2
    assert json.loads(r2.json()["choices"][0]["message"]["content"]) == {"status": "fixed", "amount": 10}

    async with sessions() as session:
        repair_rows = (await session.scalars(select(UsageLedger).where(UsageLedger.attempt_type == "schema_repair"))).all()
        assert len(repair_rows) == 1

    # 3. Failed after one repair returns 502
    p3 = FakeProvider("groq", responses=[
        {
            "id": "bad-a",
            "object": "chat.completion",
            "model": "openai/gpt-oss-20b",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "still bad"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        },
        {
            "id": "bad-b",
            "object": "chat.completion",
            "model": "openai/gpt-oss-20b",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": '{"status":"missing_amount"}'}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25},
        },
    ])
    gateway_app.state.providers = FakeRegistry([p3])
    r3 = await gateway.post("/v1/chat/completions", headers={"Authorization": f"Bearer {key}"}, json={"messages": [{"role": "user", "content": "s"}], "response_format": fmt})
    assert r3.status_code == 502
    assert r3.json()["error"]["code"] == "schema_validation_failed"
    assert p3.calls == 2


@pytest.mark.asyncio
async def test_schema_constrained_streaming_buffers_and_validates(clients):
    control, gateway, sessions = clients
    key, _ = await _create_team_key(control, sessions, budget_inr=10)
    fmt = {
        "type": "json_schema",
        "json_schema": {
            "name": "ping",
            "schema": {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]},
        },
    }
    provider = FakeProvider("groq", responses=[
        {
            "id": "s-bad",
            "object": "chat.completion",
            "model": "openai/gpt-oss-20b",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "broken"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10},
        },
        {
            "id": "s-ok",
            "object": "chat.completion",
            "model": "openai/gpt-oss-20b",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": '{"ok": true}'}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        },
    ])
    gateway_app.state.providers = FakeRegistry([provider])

    res = await gateway.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json={"stream": True, "messages": [{"role": "user", "content": "ping"}], "response_format": fmt},
    )
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/event-stream")
    assert "broken" not in res.text
    assert '{"ok":true}' in res.text.replace('\\"', '"')
    assert "data: [DONE]" in res.text
    assert provider.calls == 2
