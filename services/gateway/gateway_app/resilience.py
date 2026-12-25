from __future__ import annotations

import time
from typing import Any

from redis.asyncio import Redis


_ACQUIRE_SCRIPT = """
local state = redis.call('HGET', KEYS[1], 'state') or 'CLOSED'
local now = tonumber(ARGV[1])
if state == 'OPEN' then
  local opened_at = tonumber(redis.call('HGET', KEYS[1], 'opened_at') or '0')
  if now - opened_at < tonumber(ARGV[2]) then
    return {0, 'OPEN'}
  end
  redis.call('HSET', KEYS[1], 'state', 'HALF_OPEN', 'probe_count', 0)
  state = 'HALF_OPEN'
end
if state == 'HALF_OPEN' then
  local probes = tonumber(redis.call('HGET', KEYS[1], 'probe_count') or '0')
  if probes >= tonumber(ARGV[3]) then
    return {0, 'HALF_OPEN'}
  end
  redis.call('HINCRBY', KEYS[1], 'probe_count', 1)
end
return {1, state}
"""

_SUCCESS_SCRIPT = """
local previous = tonumber(redis.call('HGET', KEYS[1], 'latency_ms') or ARGV[1])
local current = tonumber(ARGV[1])
redis.call('HSET', KEYS[1],
  'state', 'CLOSED',
  'failures', 0,
  'probe_count', 0,
  'latency_ms', (previous * 0.8) + (current * 0.2),
  'last_success', ARGV[2],
  'availability', 'available')
return 1
"""

_FAILURE_SCRIPT = """
local state = redis.call('HGET', KEYS[1], 'state') or 'CLOSED'
local failures = redis.call('HINCRBY', KEYS[1], 'failures', 1)
redis.call('HINCRBY', KEYS[1], 'failures_total', 1)
if state == 'HALF_OPEN' or failures >= tonumber(ARGV[1]) then
  redis.call('HSET', KEYS[1],
    'state', 'OPEN',
    'opened_at', ARGV[2],
    'probe_count', 0)
end
redis.call('HSET', KEYS[1], 'last_failure', ARGV[2], 'availability', 'unavailable')
return failures
"""


class RedisResilience:
    """Redis-shared circuit state and observed provider telemetry."""

    def __init__(
        self,
        redis: Redis,
        *,
        threshold: int = 3,
        cooldown_seconds: float = 30,
        half_open_probes: int = 1,
        namespace: str = "tomato:resilience",
    ) -> None:
        self.redis = redis
        self.threshold = max(1, threshold)
        self.cooldown_seconds = max(0.0, cooldown_seconds)
        self.half_open_probes = max(1, half_open_probes)
        self.namespace = namespace

    def _key(self, provider: str) -> str:
        return f"{self.namespace}:provider:{provider}"

    async def acquire(self, provider: str) -> tuple[bool, str]:
        result = await self.redis.eval(
            _ACQUIRE_SCRIPT,
            1,
            self._key(provider),
            time.time(),
            self.cooldown_seconds,
            self.half_open_probes,
        )
        return bool(int(result[0])), str(result[1])

    async def record_success(self, provider: str, latency_ms: float) -> None:
        await self.redis.eval(
            _SUCCESS_SCRIPT,
            1,
            self._key(provider),
            max(0.0, latency_ms),
            time.time(),
        )

    async def record_failure(self, provider: str, _latency_ms: float = 0.0) -> None:
        await self.redis.eval(
            _FAILURE_SCRIPT,
            1,
            self._key(provider),
            self.threshold,
            time.time(),
        )

    async def record_fallback(self, provider: str) -> None:
        await self.redis.hincrby(self._key(provider), "fallback_count", 1)

    async def circuit_state(self, provider: str) -> str:
        values = await self.redis.hmget(self._key(provider), "state", "opened_at")
        state = values[0] or "CLOSED"
        if state == "OPEN" and values[1] is not None:
            if time.time() - float(values[1]) >= self.cooldown_seconds:
                return "HALF_OPEN"
        return state

    async def snapshot(self, providers: list[str]) -> dict[str, dict[str, Any]]:
        snapshots: dict[str, dict[str, Any]] = {}
        for provider in providers:
            values = await self.redis.hgetall(self._key(provider))
            state = values.get("state", "CLOSED")
            if (
                state == "OPEN"
                and "opened_at" in values
                and time.time() - float(values["opened_at"]) >= self.cooldown_seconds
            ):
                state = "HALF_OPEN"
            snapshots[provider] = {
                "availability": values.get("availability", "unknown"),
                "circuit_state": state,
                "observed_latency_ms": (
                    float(values["latency_ms"]) if "latency_ms" in values else None
                ),
                "failure_count": int(values.get("failures_total", 0)),
                "fallback_count": int(values.get("fallback_count", 0)),
            }
        return snapshots

    async def close(self) -> None:
        await self.redis.aclose()


async def create_redis_resilience(
    redis_url: str,
    *,
    threshold: int,
    cooldown_seconds: float,
    half_open_probes: int,
) -> RedisResilience:
    redis = Redis.from_url(redis_url, decode_responses=True)
    await redis.ping()
    return RedisResilience(
        redis,
        threshold=threshold,
        cooldown_seconds=cooldown_seconds,
        half_open_probes=half_open_probes,
    )
