"""Phase 6 tests: non-blocking bounded trace enqueue, redaction, idempotent trace worker, DLQ, and metrics."""

import json
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services" / "trace_worker"))
from gateway_app.main import app as gateway_app
from tomato_shared.models import ApiKey, Team, TraceRecord
from tomato_shared.security import hash_api_key
from tomato_shared.tracing import TracePublisher, compute_percentile, sanitize_trace_event
from trace_worker_app.worker import persist_trace_idempotent, process_stream_batch


class FakeStreamRedis:
    """Minimal async Redis Streams mock supporting xadd/xreadgroup/xack/xlen for unit tests."""

    def __init__(self):
        self.streams = {}
        self.acked = []
        self.counter = 0

    async def xadd(self, key, fields, maxlen=None, approximate=True):
        self.counter += 1
        msg_id = f"{self.counter}-0"
        self.streams.setdefault(key, []).append((msg_id, dict(fields)))
        return msg_id

    async def xreadgroup(self, groupname, consumername, streams, count=50, block=1000):
        out = []
        for key in streams:
            items = self.streams.get(key, [])[:count]
            if items:
                self.streams[key] = self.streams[key][count:]
                out.append((key, items))
        return out

    async def xack(self, key, groupname, msg_id):
        self.acked.append((key, groupname, msg_id))
        return 1

    async def xlen(self, key):
        return len(self.streams.get(key, []))

    async def aclose(self):
        return None


class OkProvider:
    name = "groq"
    model = "openai/gpt-oss-20b"

    def supports_request(self, _req):
        return True

    async def complete(self, _req):
        return {
            "id": "tr-1",
            "object": "chat.completion",
            "model": self.model,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "traced"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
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


def test_trace_publisher_is_bounded_and_sanitizes_secrets_and_pii():
    pub = TracePublisher(redis=None, max_queue_size=2)
    assert pub.enqueue({
        "request_id": "req_1",
        "api_key": "tm_live_SECRET",
        "authorization": "Bearer secret",
        "error_message": "failed for ravi@example.com phone 9876543210",
    })
    assert pub.enqueue({"request_id": "req_2"})
    # Third enqueue overflows bounded queue and drops non-blockingly!
    assert not pub.enqueue({"request_id": "req_3"})
    assert pub.dropped_count == 1
    item = pub.queue.get_nowait()
    assert "api_key" not in item and "authorization" not in item
    assert "[EMAIL]" in item["error_message"] and "[PHONE]" in item["error_message"]
    assert compute_percentile([10.0, 20.0, 30.0, 40.0, 50.0], 95) == pytest.approx(48.0)


@pytest.mark.asyncio
async def test_gateway_enqueues_trace_and_worker_persists_idempotently_with_dlq(clients, monkeypatch):
    control, gateway, sessions = clients
    res = await control.post("/api/eval/team", json={"blocked_topics": ["forbidden"]})
    api_key = res.json()["api_key"]
    digest = hash_api_key(api_key, "")
    async with sessions() as session:
        key_row = await session.scalar(select(ApiKey).where(ApiKey.key_hash == digest))
        team = await session.get(Team, key_row.team_id)

    fake_redis = FakeStreamRedis()
    pub = TracePublisher(redis=fake_redis, max_queue_size=32)
    gateway_app.state.trace_publisher = pub
    gateway_app.state.providers = FakeRegistry([OkProvider()])

    # 1. Valid request emits ok trace
    r_ok = await gateway.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json={"messages": [{"role": "user", "content": "Contact me at test@example.com"}]},
    )
    assert r_ok.status_code == 200
    assert "X-Tomato-Request-Id" in r_ok.headers

    # 2. Blocked request also emits rejected trace
    r_blk = await gateway.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json={"messages": [{"role": "user", "content": "Tell me forbidden info"}]},
    )
    assert r_blk.status_code == 400

    published = await pub.flush_once()
    assert published == 2

    # 3. Inject duplicate + poison message to verify idempotency and DLQ
    first_payload = fake_redis.streams["tomato:traces:stream"][0][1]["payload"]
    await fake_redis.xadd("tomato:traces:stream", {"payload": first_payload})
    await fake_redis.xadd("tomato:traces:stream", {"payload": "{not-valid-json", "_retries": "2"})

    stats = await process_stream_batch(fake_redis, sessions, count=10, max_retries=3)
    assert stats["processed"] == 2
    assert stats["duplicates"] == 1
    assert stats["dlq"] == 1
    assert len(fake_redis.streams.get("tomato:traces:dlq", [])) == 1

    # 4. Control-plane overview & trace detail return real persisted data
    monkeypatch.setattr(
        "control_plane_app.routes.get_settings",
        lambda: type("S", (), {"admin_api_key": "admin-secret", "api_key_pepper": ""})(),
    )
    admin_headers = {"Authorization": "Bearer admin-secret"}
    overview = await control.get("/api/admin/metrics/overview", headers=admin_headers)
    assert overview.status_code == 200
    ov = overview.json()
    assert ov["total_requests"] == 2
    assert ov["error_count"] == 1
    assert ov["p50_latency_ms"] is not None
    assert len(ov["spend_by_team"]) == 1

    listed = await control.get("/api/admin/traces", headers=admin_headers)
    assert listed.status_code == 200
    assert len(listed.json()["traces"]) == 2
    req_id = r_ok.headers["X-Tomato-Request-Id"]
    detail = await control.get(f"/api/admin/traces/{req_id}", headers=admin_headers)
    assert detail.status_code == 200
    assert detail.json()["guardrail_decisions"]["pii_redacted"]["email"] == 1

    # 5. Gateway Prometheus endpoint responds with valid text exposition
    prom = await gateway.get("/metrics")
    assert prom.status_code == 200
    assert "tomato_gateway_trace_published_total 2" in prom.text
