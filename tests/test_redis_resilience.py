import asyncio
import os
import uuid

import pytest
from redis.asyncio import Redis
from redis.exceptions import RedisError

from gateway_app.resilience import RedisResilience


@pytest.mark.asyncio
async def test_redis_breaker_is_shared_and_allows_one_half_open_probe():
    redis_url = os.environ.get("TEST_REDIS_URL", "redis://localhost:6379/15")
    client = Redis.from_url(
        redis_url,
        decode_responses=True,
        socket_connect_timeout=0.25,
        socket_timeout=0.25,
    )
    try:
        try:
            await client.ping()
        except RedisError as exc:
            pytest.skip(f"local Redis integration unavailable: {exc.__class__.__name__}")

        provider = f"probe-{uuid.uuid4().hex}"
        breaker_a = RedisResilience(
            client,
            threshold=2,
            cooldown_seconds=60,
            half_open_probes=1,
            namespace=f"tomato:test:{uuid.uuid4().hex}",
        )
        breaker_b = RedisResilience(
            client,
            threshold=2,
            cooldown_seconds=60,
            half_open_probes=1,
            namespace=breaker_a.namespace,
        )
        try:
            assert await breaker_a.acquire(provider) == (True, "CLOSED")
            await breaker_a.record_failure(provider)
            await breaker_b.record_failure(provider)
            assert await breaker_a.circuit_state(provider) == "OPEN"
            await client.hset(breaker_a._key(provider), "opened_at", 0)
            attempts = await asyncio.gather(
                breaker_a.acquire(provider),
                breaker_b.acquire(provider),
            )
            assert sum(admitted for admitted, _ in attempts) == 1
            assert all(state == "HALF_OPEN" for _, state in attempts)
            await breaker_b.record_success(provider, 12.5)
            assert await breaker_a.circuit_state(provider) == "CLOSED"
            metrics = (await breaker_a.snapshot([provider]))[provider]
            assert metrics["availability"] == "available"
            assert metrics["observed_latency_ms"] == pytest.approx(12.5)
            assert metrics["failure_count"] == 2
        finally:
            await client.delete(breaker_a._key(provider))
    finally:
        await client.aclose()
