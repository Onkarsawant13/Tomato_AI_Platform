"""Bounded non-blocking Redis Streams trace publisher and Prometheus-compatible counters."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from redis.asyncio import Redis

from tomato_shared.guardrails import redact_text

logger = logging.getLogger(__name__)

TRACE_STREAM_KEY = "tomato:traces:stream"
TRACE_DLQ_KEY = "tomato:traces:dlq"
TRACE_CONSUMER_GROUP = "tomato-trace-workers"
_SECRET_KEYS = frozenset({"authorization", "api_key", "key", "password", "secret", "token", "x-goog-api-key"})


def sanitize_trace_event(event: dict[str, Any]) -> dict[str, Any]:
    """Ensure trace payloads never contain raw secrets or unredacted PII."""
    clean: dict[str, Any] = {}
    for key, value in event.items():
        if key.lower() in _SECRET_KEYS:
            continue
        if isinstance(value, str):
            clean[key] = redact_text(value)
        elif isinstance(value, list):
            clean[key] = [
                {k: redact_text(v) if isinstance(v, str) else v for k, v in item.items() if k.lower() not in _SECRET_KEYS}
                if isinstance(item, dict)
                else item
                for item in value
            ]
        elif isinstance(value, dict):
            clean[key] = {
                k: redact_text(v) if isinstance(v, str) else v
                for k, v in value.items()
                if k.lower() not in _SECRET_KEYS
            }
        else:
            clean[key] = value
    return clean


class TracePublisher:
    """Bounded in-process queue that drains trace events to Redis Streams without blocking hot path."""

    def __init__(
        self,
        redis: Redis | None = None,
        *,
        stream_key: str = TRACE_STREAM_KEY,
        max_queue_size: int = 1024,
        stream_maxlen: int = 50_000,
    ) -> None:
        self.redis = redis
        self.stream_key = stream_key
        self.stream_maxlen = stream_maxlen
        self.queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=max_queue_size)
        self.enqueued_count = 0
        self.published_count = 0
        self.dropped_count = 0
        self.publish_error_count = 0
        self._task: asyncio.Task[None] | None = None
        self._stopping = False

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stopping = False
            self._task = asyncio.create_task(self._drain_loop())

    def enqueue(self, event: dict[str, Any]) -> bool:
        """Non-blocking bounded enqueue. Drops event and increments metric when full."""
        sanitized = sanitize_trace_event(event)
        try:
            self.queue.put_nowait(sanitized)
            self.enqueued_count += 1
            return True
        except asyncio.QueueFull:
            self.dropped_count += 1
            return False

    async def flush_once(self) -> int:
        published = 0
        while not self.queue.empty():
            try:
                event = self.queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            try:
                if self.redis is not None:
                    await self.redis.xadd(
                        self.stream_key,
                        {"payload": json.dumps(event, separators=(",", ":"), default=str)},
                        maxlen=self.stream_maxlen,
                        approximate=True,
                    )
                    self.published_count += 1
                    published += 1
                else:
                    self.dropped_count += 1
            except Exception as exc:
                self.publish_error_count += 1
                self.dropped_count += 1
                logger.warning("Trace publish failed (non-fatal): %s", exc.__class__.__name__)
            finally:
                self.queue.task_done()
        return published

    async def _drain_loop(self) -> None:
        while not self._stopping:
            try:
                event = await asyncio.wait_for(self.queue.get(), timeout=0.5)
            except TimeoutError:
                continue
            except asyncio.CancelledError:
                break
            try:
                if self.redis is not None:
                    await self.redis.xadd(
                        self.stream_key,
                        {"payload": json.dumps(event, separators=(",", ":"), default=str)},
                        maxlen=self.stream_maxlen,
                        approximate=True,
                    )
                    self.published_count += 1
                else:
                    self.dropped_count += 1
            except Exception as exc:
                self.publish_error_count += 1
                self.dropped_count += 1
                logger.warning("Trace stream write failed (non-fatal): %s", exc.__class__.__name__)
            finally:
                self.queue.task_done()

    async def close(self) -> None:
        self._stopping = True
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        if self.redis is not None:
            await self.redis.aclose()


def compute_percentile(values: list[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    idx = (len(ordered) - 1) * (percentile / 100.0)
    lo = int(idx)
    hi = min(lo + 1, len(ordered) - 1)
    frac = idx - lo
    return ordered[lo] + (ordered[hi] - ordered[lo]) * frac


def format_prometheus_metrics(metrics: dict[str, int | float]) -> str:
    lines = []
    for name, value in metrics.items():
        safe = name.replace("-", "_")
        lines.append(f"# TYPE {safe} gauge")
        lines.append(f"{safe} {value}")
    return "\n".join(lines) + "\n"
