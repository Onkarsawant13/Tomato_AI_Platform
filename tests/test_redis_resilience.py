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


@pytest.mark.asyncio
async def test_redis_rpm_and_concurrent_budget_reservations_are_atomic():
    from tomato_shared.budgets import RedisBudgetLimiter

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

        ns = f"tomato:test-gov:{uuid.uuid4().hex}"
        limiter_a = RedisBudgetLimiter(client, namespace=ns)
        limiter_b = RedisBudgetLimiter(client, namespace=ns)
        key_id = uuid.uuid4()
        team_id = uuid.uuid4()
        period = "2026-12"
        try:
            # 1. RPM limit of 2 across two limiter instances allows exactly 2 of 5 concurrent requests.
            rpm_results = await asyncio.gather(
                limiter_a.check_rpm(key_id, 2),
                limiter_b.check_rpm(key_id, 2),
                limiter_a.check_rpm(key_id, 2),
                limiter_b.check_rpm(key_id, 2),
                limiter_a.check_rpm(key_id, 2),
            )
            assert sum(1 for r in rpm_results if r.allowed) == 2
            assert all(r.retry_after_seconds >= 1 for r in rpm_results if not r.allowed)

            # 2. Budget of 5000 micro-INR across 5 concurrent 3000 micro-INR reservations allows exactly 1.
            budget_results = await asyncio.gather(*[
                (limiter_a if i % 2 == 0 else limiter_b).reserve(
                    team_id=team_id,
                    period=period,
                    reserve_micro_inr=3000,
                    reserve_tokens=100,
                    budget_micro_inr=5000,
                    token_budget=500,
                )
                for i in range(5)
            ])
            assert sum(1 for ok, _ in budget_results if ok) == 1
            snap = await limiter_a.snapshot(team_id, period)
            assert snap["reserved_micro_inr"] == 3000
            assert snap["reserved_tokens"] == 100
        finally:
            await client.delete(limiter_a._rpm_key(str(key_id)))
            await client.delete(limiter_a._budget_key(str(team_id), period))
    finally:
        await client.aclose()
