"""Independent trace worker consuming Redis Streams with consumer groups, idempotency, retries, and DLQ."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from typing import Any

from redis.asyncio import Redis
from redis.exceptions import ResponseError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tomato_shared.db import SessionFactory
from tomato_shared.guardrails import redact_text
from tomato_shared.models import TraceRecord
from tomato_shared.settings import get_settings
from tomato_shared.tracing import TRACE_CONSUMER_GROUP, TRACE_DLQ_KEY, TRACE_STREAM_KEY

logger = logging.getLogger(__name__)
MAX_RETRIES = 3


async def ensure_consumer_group(
    redis: Redis,
    stream_key: str = TRACE_STREAM_KEY,
    group_name: str = TRACE_CONSUMER_GROUP,
) -> None:
    try:
        await redis.xgroup_create(stream_key, group_name, id="0", mkstream=True)
    except ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise


async def persist_trace_idempotent(session: AsyncSession, payload: dict[str, Any]) -> bool:
    """Persist one trace record idempotently by request_id. Returns True if newly inserted."""
    request_id = str(payload.get("request_id") or "").strip()
    if not request_id:
        raise ValueError("Trace payload missing request_id")
    existing = await session.scalar(
        select(TraceRecord.id).where(TraceRecord.request_id == request_id)
    )
    if existing is not None:
        return False

    team_raw = payload.get("team_id")
    team_uuid = uuid.UUID(team_raw) if team_raw else None
    err_msg = payload.get("error_message")
    record = TraceRecord(
        request_id=request_id,
        team_id=team_uuid,
        route=str(payload.get("route") or "default")[:120],
        policy=str(payload.get("policy") or "cheapest")[:32],
        requested_model=str(payload.get("requested_model") or "auto")[:120],
        provider=payload.get("provider"),
        model=payload.get("model"),
        attempts=payload.get("attempts") or [],
        retry_count=int(payload.get("retry_count") or 0),
        fallback_used=bool(payload.get("fallback_used")),
        input_tokens=payload.get("input_tokens"),
        output_tokens=payload.get("output_tokens"),
        total_tokens=payload.get("total_tokens"),
        reference_cost_micro_inr=payload.get("reference_cost_micro_inr"),
        actual_billed_cost_micro_inr=None,
        total_latency_ms=float(payload.get("total_latency_ms") or 0.0),
        ttft_ms=payload.get("ttft_ms"),
        gateway_overhead_ms=payload.get("gateway_overhead_ms"),
        cache_hit=bool(payload.get("cache_hit")),
        cache_match_type=payload.get("cache_match_type"),
        guardrail_decisions=payload.get("guardrail_decisions") or {},
        prompt_version=payload.get("prompt_version"),
        status_code=int(payload.get("status_code") or 200),
        status=str(payload.get("status") or "ok")[:24],
        error_code=payload.get("error_code"),
        error_message=redact_text(str(err_msg))[:500] if err_msg else None,
    )
    session.add(record)
    await session.commit()
    return True


async def process_stream_batch(
    redis: Redis,
    session_factory: Any,
    *,
    stream_key: str = TRACE_STREAM_KEY,
    dlq_key: str = TRACE_DLQ_KEY,
    group_name: str = TRACE_CONSUMER_GROUP,
    consumer_name: str = "worker-1",
    count: int = 50,
    block_ms: int = 1000,
    max_retries: int = MAX_RETRIES,
) -> dict[str, int]:
    """Read, idempotently persist, ACK, retry, or DLQ one batch from Redis Streams."""
    stats = {"processed": 0, "duplicates": 0, "dlq": 0, "retried": 0}
    messages = await redis.xreadgroup(
        groupname=group_name,
        consumername=consumer_name,
        streams={stream_key: ">"},
        count=count,
        block=block_ms,
    )
    if not messages:
        return stats
    for _, entries in messages:
        for msg_id, fields in entries:
            raw_payload = fields.get("payload")
            retries = int(fields.get("_retries") or 0)
            try:
                if not raw_payload:
                    raise ValueError("Missing payload field")
                data = json.loads(raw_payload)
                async with session_factory() as session:
                    inserted = await persist_trace_idempotent(session, data)
                await redis.xack(stream_key, group_name, msg_id)
                if inserted:
                    stats["processed"] += 1
                else:
                    stats["duplicates"] += 1
            except Exception as exc:
                if retries + 1 >= max_retries:
                    await redis.xadd(
                        dlq_key,
                        {
                            "origin_id": msg_id,
                            "error": str(exc)[:300],
                            "payload": raw_payload or "",
                        },
                        maxlen=10_000,
                        approximate=True,
                    )
                    await redis.xack(stream_key, group_name, msg_id)
                    stats["dlq"] += 1
                else:
                    await redis.xadd(
                        stream_key,
                        {"payload": raw_payload or "", "_retries": str(retries + 1)},
                        maxlen=50_000,
                        approximate=True,
                    )
                    await redis.xack(stream_key, group_name, msg_id)
                    stats["retried"] += 1
    return stats


async def worker_loop() -> None:
    settings = get_settings()
    consumer = os.getenv("TRACE_CONSUMER_NAME", f"worker-{os.getpid()}")
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    await redis.ping()
    await ensure_consumer_group(redis)
    logger.info("Trace worker started (consumer=%s)", consumer)
    try:
        while True:
            try:
                await process_stream_batch(
                    redis, SessionFactory, consumer_name=consumer, block_ms=2000
                )
            except Exception as exc:
                logger.warning("Trace worker batch error: %s", exc)
                await asyncio.sleep(1.0)
    finally:
        await redis.aclose()


if __name__ == "__main__":
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
    asyncio.run(worker_loop())
