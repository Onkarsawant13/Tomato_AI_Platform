"""Regression tests for PII redaction boundaries across emails, phones, Aadhaar, PAN, providers, traces, and logs."""

from __future__ import annotations

import json
import logging

import pytest
from sqlalchemy import select

from gateway_app.main import app as gateway_app
from tomato_shared.guardrails import RedactionResult, redact_text
from tomato_shared.models import PolicyViolation, TraceRecord
from tomato_shared.providers.base import ProviderError
from tomato_shared.tracing import sanitize_trace_event
from trace_worker_app.worker import persist_trace_idempotent


class _CapturingProvider:
    def __init__(self, name: str = "groq", model: str = "openai/gpt-oss-20b", error: Exception | None = None):
        self.name = name
        self.model = model
        self.error = error
        self.calls = 0
        self.received: list[dict] = []

    def supports_request(self, _request: dict) -> bool:
        return True

    async def complete(self, request: dict) -> dict:
        self.calls += 1
        self.received.append(request)
        if self.error is not None:
            raise self.error
        return {
            "id": f"cmpl-pii-{self.calls}",
            "object": "chat.completion",
            "model": self.model,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "received"},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16},
        }


class _SingleRegistry:
    def __init__(self, providers: list):
        self.providers = providers
        self.prices = {"groq": (0.17, 0.36)}
        self.reference_price_sources = {"groq": "https://example.invalid/groq"}

    def configured(self):
        return self.providers

    def order_by_configured_cost(self, candidates, _request=None):
        return list(candidates)


@pytest.mark.parametrize(
    ("raw", "expected", "expected_count"),
    [
        ("qa@example.com, demo@example.in.", "[EMAIL], [EMAIL].", 2),
        (
            "[qa@example.com](mailto:qa@example.com), [demo@example.in](mailto:demo@example.in).",
            "[[EMAIL]](mailto:[EMAIL]), [[EMAIL]](mailto:[EMAIL]).",
            4,
        ),
        ("Email me at demo@example.in.", "Email me at [EMAIL].", 1),
        ("Email me at demo@example.in,", "Email me at [EMAIL],", 1),
        ("Is it demo@example.in?", "Is it [EMAIL]?", 1),
        ("Urgent: demo@example.in!", "Urgent: [EMAIL]!", 1),
        ("Primary: demo@example.in; backup follows", "Primary: [EMAIL]; backup follows", 1),
        ("demo@example.in: please confirm", "[EMAIL]: please confirm", 1),
        ("Contact (demo@example.in)", "Contact ([EMAIL])", 1),
        ("Contact [demo@example.in]", "Contact [[EMAIL]]", 1),
        ("Contact {demo@example.in}", "Contact {[EMAIL]}", 1),
        ("Contact <demo@example.in>", "Contact <[EMAIL]>", 1),
        ("Forward to user@sub.example.co.uk.", "Forward to [EMAIL].", 1),
        ("Check ellipsis user@example.in...", "Check ellipsis [EMAIL]...", 1),
        ('Quoted "user@example.in".', 'Quoted "[EMAIL]".', 1),
        ("Multi: (a@example.com); b@example.in! c@example.org?", "Multi: ([EMAIL]); [EMAIL]! [EMAIL]?", 3),
        ("Domain intact: user@example.co.uk", "Domain intact: [EMAIL]", 1),
        ("Do not truncate user@example.com-extra", "Do not truncate user@example.com-extra", 0),
        ("Do not truncate user@example.com1", "Do not truncate user@example.com1", 0),
    ],
)
def test_email_redaction_punctuation_and_boundaries(raw: str, expected: str, expected_count: int):
    stats = RedactionResult()
    redacted = redact_text(raw, stats)
    assert redacted == expected
    assert stats.counts.get("email", 0) == expected_count


@pytest.mark.parametrize("suffix", [".", ",", "?", "!", ";", ":", ")", "]", "}", ">"])
def test_phone_aadhaar_pan_redaction_with_trailing_punctuation(suffix: str):
    raw = (
        f"Phone +91 98765 43210{suffix} "
        f"local 09876543210{suffix} "
        f"bare 9876543210{suffix} "
        f"Aadhaar 2345 6789 0123{suffix} "
        f"alt 4567-8901-2345{suffix} "
        f"bare_id 345678901234{suffix} "
        f"PAN ABCDE1234F{suffix}"
    )
    stats = RedactionResult()
    redacted = redact_text(raw, stats)
    assert redacted == (
        f"Phone [PHONE]{suffix} "
        f"local [PHONE]{suffix} "
        f"bare [PHONE]{suffix} "
        f"Aadhaar [AADHAAR]{suffix} "
        f"alt [AADHAAR]{suffix} "
        f"bare_id [AADHAAR]{suffix} "
        f"PAN [PAN]{suffix}"
    )
    assert stats.counts == {"aadhaar": 3, "pan": 1, "phone": 3}


@pytest.mark.asyncio
async def test_unredacted_pii_never_reaches_provider_traces_violations_or_logs(clients, caplog):
    control, gateway, sessions = clients
    team_res = await control.post("/api/eval/team", json={"rpm": 10, "budget_inr": 10})
    assert team_res.status_code == 200
    api_key = team_res.json()["api_key"]

    provider = _CapturingProvider()
    gateway_app.state.providers = _SingleRegistry([provider])

    raw_values = (
        "qa@example.com",
        "demo@example.in",
        "98765 43210",
        "2345 6789 0123",
        "ABCDE1234F",
    )
    user_message = (
        "Contacts: qa@example.com, demo@example.in. "
        "Phone: +91 98765 43210; Aadhaar: 2345 6789 0123! PAN: (ABCDE1234F)."
    )

    caplog.set_level(logging.DEBUG)
    res = await gateway.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json={
            "model": "auto",
            "messages": [{"role": "user", "content": user_message}],
        },
    )
    assert res.status_code == 200
    assert provider.calls == 1

    sent_payload = json.dumps(provider.received[0])
    for secret in raw_values:
        assert secret not in sent_payload
    assert "[EMAIL], [EMAIL]." in provider.received[0]["messages"][0]["content"]
    assert "[PHONE]" in sent_payload
    assert "[AADHAAR]" in sent_payload
    assert "[PAN]" in sent_payload

    publisher = gateway_app.state.trace_publisher
    queued_events = []
    while not publisher.queue.empty():
        queued_events.append(publisher.queue.get_nowait())
    assert len(queued_events) == 1

    async with sessions() as session:
        inserted = await persist_trace_idempotent(session, queued_events[0])
        assert inserted is True
        trace = (await session.scalars(select(TraceRecord))).one()
        violation = (await session.scalars(select(PolicyViolation))).one()

    serialized_trace = json.dumps(
        {
            "route": trace.route,
            "requested_model": trace.requested_model,
            "guardrail_decisions": trace.guardrail_decisions,
            "error_message": trace.error_message,
            "attempts": trace.attempts,
        }
    )
    serialized_violation = json.dumps(
        {"rule": violation.rule, "details": violation.details}
    )
    assert trace.guardrail_decisions["pii_redacted"] == {
        "email": 2,
        "aadhaar": 1,
        "pan": 1,
        "phone": 1,
    }
    for secret in raw_values:
        assert secret not in serialized_trace
        assert secret not in serialized_violation
        assert secret not in caplog.text


@pytest.mark.asyncio
async def test_provider_error_with_punctuated_email_is_redacted_in_response_and_trace(clients, caplog):
    control, gateway, sessions = clients
    team_res = await control.post("/api/eval/team", json={"rpm": 10, "budget_inr": 10})
    assert team_res.status_code == 200
    api_key = team_res.json()["api_key"]

    provider = _CapturingProvider(
        error=ProviderError("groq", "Upstream rejected qa@example.com, demo@example.in.", 502)
    )
    gateway_app.state.providers = _SingleRegistry([provider])

    caplog.set_level(logging.DEBUG)
    res = await gateway.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json={"model": "auto", "messages": [{"role": "user", "content": "hello"}]},
    )
    assert res.status_code == 502
    assert "qa@example.com" not in res.text
    assert "demo@example.in" not in res.text
    assert "[EMAIL], [EMAIL]." in res.text

    publisher = gateway_app.state.trace_publisher
    event = publisher.queue.get_nowait()
    event_json = json.dumps(event)
    assert "qa@example.com" not in event_json
    assert "demo@example.in" not in event_json
    assert "qa@example.com" not in caplog.text
    assert "demo@example.in" not in caplog.text

    sanitized = sanitize_trace_event({"error_message": "Failed for demo@example.in."})
    assert sanitized["error_message"] == "Failed for [EMAIL]."

    async with sessions() as session:
        assert await persist_trace_idempotent(session, event) is True
        trace = (await session.scalars(select(TraceRecord))).one()
        assert trace.error_message is not None
        assert "qa@example.com" not in trace.error_message
        assert "demo@example.in" not in trace.error_message
        assert "[EMAIL], [EMAIL]." in trace.error_message
