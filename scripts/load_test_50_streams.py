"""Reproducible 50-concurrent-stream gateway overhead benchmark (synthetic provider fixture).

IMPORTANT: This script uses an in-process controlled streaming provider fixture ONLY for
benchmarking gateway overhead without exhausting free-tier API quotas.
Synthetic providers are NEVER used in the production runtime.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages"))
sys.path.insert(0, str(ROOT / "services" / "gateway"))

from httpx import ASGITransport, AsyncClient

from gateway_app.main import app as gateway_app
from gateway_app.routes import authenticate_team
from tomato_shared.budgets import RateLimitResult
from tomato_shared.db import get_session
from tomato_shared.models import Team
from tomato_shared.tracing import TracePublisher, compute_percentile

CONCURRENCY = 50
PROVIDER_FIRST_CHUNK_DELAY_S = 0.020
PROVIDER_INTER_CHUNK_DELAY_S = 0.010


class SyntheticBenchProvider:
    name = "groq"
    model = "openai/gpt-oss-20b"

    def supports_request(self, _req):
        return True

    async def complete(self, _req):
        raise AssertionError("Streaming benchmark only")

    async def stream(self, _req):
        await asyncio.sleep(PROVIDER_FIRST_CHUNK_DELAY_S)
        yield {
            "id": f"bench-{uuid.uuid4().hex[:8]}",
            "object": "chat.completion.chunk",
            "model": self.model,
            "choices": [{"index": 0, "delta": {"content": "hello "}, "finish_reason": None}],
        }
        await asyncio.sleep(PROVIDER_INTER_CHUNK_DELAY_S)
        yield {
            "choices": [{"index": 0, "delta": {"content": "world"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14},
        }


class BenchResilience:
    async def acquire(self, _provider):
        return True, "CLOSED"

    async def record_success(self, _provider, _ms):
        return None

    async def record_failure(self, _provider, _ms=0.0):
        return None

    async def record_fallback(self, _provider):
        return None

    async def snapshot(self, providers):
        return {p: {"availability": "available", "circuit_state": "CLOSED", "observed_latency_ms": 20.0} for p in providers}


class BenchLimiter:
    async def check_rpm(self, _key, _limit):
        return RateLimitResult(allowed=True, remaining=9999, retry_after_seconds=0)

    async def ensure_hydrated(self, _s, _t, _p):
        return None

    async def reserve(self, **_kw):
        return True, "ok"

    async def finalize(self, **_kw):
        return None


class NoPolicyResult:
    def scalar_one_or_none(self):
        return None


class NoDbSession:
    async def execute(self, _):
        return NoPolicyResult()


async def main() -> None:
    team = Team(id=uuid.uuid4(), name="bench-team", rpm_limit=None, budget_inr=None, blocked_topics=[])

    async def fake_team():
        return team

    async def fake_session():
        yield NoDbSession()

    gateway_app.dependency_overrides[authenticate_team] = fake_team
    gateway_app.dependency_overrides[get_session] = fake_session
    gateway_app.state.providers = type("R", (), {"configured": lambda self: [SyntheticBenchProvider()], "prices": {"groq": (0.17, 0.36)}, "reference_price_sources": {"groq": "bench"}})()
    gateway_app.state.resilience = BenchResilience()
    gateway_app.state.budget_limiter = BenchLimiter()
    gateway_app.state.embedder = None
    pub = TracePublisher(redis=None, max_queue_size=2048)
    gateway_app.state.trace_publisher = pub

    payload = {"model": "auto", "stream": True, "messages": [{"role": "user", "content": "benchmark"}]}
    headers = {"Authorization": "Bearer bench-key"}

    e2e_ms: list[float] = []
    ttft_ms: list[float] = []
    overhead_ms: list[float] = []
    errors = 0

    wall_start = time.perf_counter()
    async with AsyncClient(transport=ASGITransport(app=gateway_app), base_url="http://gateway") as client:
        async def run_one():
            nonlocal errors
            t0 = time.perf_counter()
            first = None
            async with client.stream("POST", "/v1/chat/completions", headers=headers, json=payload) as resp:
                if resp.status_code != 200:
                    errors += 1
                    return
                async for line in resp.aiter_lines():
                    if line.startswith("data:") and first is None:
                        first = time.perf_counter()
            t1 = time.perf_counter()
            e2e = (t1 - t0) * 1000.0
            e2e_ms.append(e2e)
            if first is not None:
                ttft = (first - t0) * 1000.0
                ttft_ms.append(ttft)
            # Exclude configured synthetic provider sleep times (first chunk + inter-chunk).
            synth_provider_ms = (PROVIDER_FIRST_CHUNK_DELAY_S + PROVIDER_INTER_CHUNK_DELAY_S) * 1000.0
            overhead_ms.append(max(0.0, e2e - synth_provider_ms))

        await asyncio.gather(*(run_one() for _ in range(CONCURRENCY)))
    wall_s = time.perf_counter() - wall_start

    results = {
        "benchmark_type": "synthetic_controlled_provider_in_process",
        "concurrency": CONCURRENCY,
        "provider_first_chunk_delay_ms": PROVIDER_FIRST_CHUNK_DELAY_S * 1000.0,
        "provider_inter_chunk_delay_ms": PROVIDER_INTER_CHUNK_DELAY_S * 1000.0,
        "errors": errors,
        "error_rate": errors / CONCURRENCY,
        "throughput_rps": round(CONCURRENCY / wall_s, 2),
        "p50_e2e_ms": round(compute_percentile(e2e_ms, 50) or 0.0, 2),
        "p95_e2e_ms": round(compute_percentile(e2e_ms, 95) or 0.0, 2),
        "p50_ttft_ms": round(compute_percentile(ttft_ms, 50) or 0.0, 2),
        "p95_ttft_ms": round(compute_percentile(ttft_ms, 95) or 0.0, 2),
        "p50_gateway_overhead_ms": round(compute_percentile(overhead_ms, 50) or 0.0, 2),
        "p95_gateway_overhead_ms": round(compute_percentile(overhead_ms, 95) or 0.0, 2),
        "target_p95_overhead_under_50ms": (compute_percentile(overhead_ms, 95) or 999.0) < 50.0,
    }
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
