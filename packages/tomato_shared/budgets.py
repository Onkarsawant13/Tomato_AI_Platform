"""Atomic Redis rate limiting, integer micro-INR / Decimal budget accounting, and durable reconciliation."""

from __future__ import annotations

import json
import math
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from tomato_shared.models import UsageLedger, UsageReservation

MICRO_INR_PER_INR = 1_000_000
TOKENS_PER_MILLION = Decimal("1000000")

# Atomic sliding-window RPM script.
# KEYS[1] = sorted set key for API key
# ARGV[1] = now_ms, ARGV[2] = window_ms (60000), ARGV[3] = limit, ARGV[4] = unique member
_RPM_SCRIPT = """
local key = KEYS[1]
local now_ms = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]

redis.call('ZREMRANGEBYSCORE', key, '-inf', now_ms - window_ms)
local count = redis.call('ZCARD', key)
if count >= limit then
  local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
  local retry_ms = window_ms
  if #oldest == 2 then
    retry_ms = math.max(1, (tonumber(oldest[2]) + window_ms) - now_ms)
  end
  return {0, 0, retry_ms}
end
redis.call('ZADD', key, now_ms, member)
redis.call('PEXPIRE', key, window_ms + 5000)
return {1, limit - count - 1, 0}
"""

# Atomic budget reservation script.
# KEYS[1] = budget hash key for (team_id, period)
# ARGV[1] = reserve_micro_inr, ARGV[2] = reserve_tokens
# ARGV[3] = budget_micro_inr (-1 if unlimited), ARGV[4] = token_budget (-1 if unlimited)
# ARGV[5] = ttl_seconds
_RESERVE_BUDGET_SCRIPT = """
local key = KEYS[1]
local req_inr = tonumber(ARGV[1])
local req_tok = tonumber(ARGV[2])
local max_inr = tonumber(ARGV[3])
local max_tok = tonumber(ARGV[4])
local ttl = tonumber(ARGV[5])

local spent_inr = tonumber(redis.call('HGET', key, 'spent_micro_inr') or '0')
local res_inr = tonumber(redis.call('HGET', key, 'reserved_micro_inr') or '0')
local hold_inr = tonumber(redis.call('HGET', key, 'conservative_hold_micro_inr') or '0')
local spent_tok = tonumber(redis.call('HGET', key, 'spent_tokens') or '0')
local res_tok = tonumber(redis.call('HGET', key, 'reserved_tokens') or '0')
local hold_tok = tonumber(redis.call('HGET', key, 'conservative_hold_tokens') or '0')

if max_inr >= 0 and (spent_inr + res_inr + hold_inr + req_inr) > max_inr then
  return {0, 'inr_budget_exceeded', spent_inr + res_inr + hold_inr}
end
if max_tok >= 0 and (spent_tok + res_tok + hold_tok + req_tok) > max_tok then
  return {0, 'token_budget_exceeded', spent_tok + res_tok + hold_tok}
end

redis.call('HINCRBY', key, 'reserved_micro_inr', req_inr)
redis.call('HINCRBY', key, 'reserved_tokens', req_tok)
redis.call('HSET', key, 'initialized', '1')
redis.call('EXPIRE', key, ttl)
return {1, 'ok', res_inr + req_inr}
"""

# Atomic budget reconciliation script.
# mode: 'reconcile' | 'release' | 'hold'
_RECONCILE_BUDGET_SCRIPT = """
local key = KEYS[1]
local mode = ARGV[1]
local res_inr = tonumber(ARGV[2])
local res_tok = tonumber(ARGV[3])
local act_inr = tonumber(ARGV[4])
local act_tok = tonumber(ARGV[5])
local ttl = tonumber(ARGV[6])

local cur_res_inr = tonumber(redis.call('HGET', key, 'reserved_micro_inr') or '0')
local cur_res_tok = tonumber(redis.call('HGET', key, 'reserved_tokens') or '0')
local new_res_inr = math.max(0, cur_res_inr - res_inr)
local new_res_tok = math.max(0, cur_res_tok - res_tok)
redis.call('HSET', key, 'reserved_micro_inr', new_res_inr, 'reserved_tokens', new_res_tok)

if mode == 'reconcile' then
  redis.call('HINCRBY', key, 'spent_micro_inr', act_inr)
  redis.call('HINCRBY', key, 'spent_tokens', act_tok)
elseif mode == 'hold' then
  redis.call('HINCRBY', key, 'conservative_hold_micro_inr', res_inr)
  redis.call('HINCRBY', key, 'conservative_hold_tokens', res_tok)
end
redis.call('EXPIRE', key, ttl)
return 1
"""


def current_budget_period(now: datetime | None = None, mode: str = "monthly") -> str:
    dt = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if mode == "daily":
        return dt.strftime("%Y-%m-%d")
    return dt.strftime("%Y-%m")


def inr_to_micro_inr(value: Decimal | int | str | float | None) -> int | None:
    if value is None:
        return None
    dec = value if isinstance(value, Decimal) else Decimal(str(value))
    return int((dec * Decimal(MICRO_INR_PER_INR)).to_integral_value(rounding=ROUND_HALF_UP))


def micro_inr_to_inr_str(micro_inr: int | None) -> str | None:
    if micro_inr is None:
        return None
    value = Decimal(micro_inr) / Decimal(MICRO_INR_PER_INR)
    return format(value.quantize(Decimal("0.000001")), "f")


def compute_reference_cost_micro_inr(
    input_tokens: int,
    output_tokens: int,
    input_price_usd_per_million: Decimal | str | float | None,
    output_price_usd_per_million: Decimal | str | float | None,
    usd_to_inr_rate: Decimal | str | float,
    *,
    round_up: bool = False,
) -> int | None:
    if input_price_usd_per_million is None or output_price_usd_per_million is None:
        return None
    in_price = Decimal(str(input_price_usd_per_million))
    out_price = Decimal(str(output_price_usd_per_million))
    fx = Decimal(str(usd_to_inr_rate))
    cost_usd = (
        Decimal(max(0, input_tokens)) * in_price
        + Decimal(max(0, output_tokens)) * out_price
    ) / TOKENS_PER_MILLION
    cost_micro_inr = cost_usd * fx * Decimal(MICRO_INR_PER_INR)
    rounding = ROUND_CEILING if round_up else ROUND_HALF_UP
    return int(cost_micro_inr.to_integral_value(rounding=rounding))


def estimate_input_tokens(payload: dict[str, Any]) -> int:
    messages = payload.get("messages", [])
    tools = payload.get("tools", [])
    serialized = json.dumps({"messages": messages, "tools": tools}, separators=(",", ":"), default=str)
    # Conservative estimate (~3 chars/token + per-message overhead)
    char_est = max(1, math.ceil(len(serialized) / 3))
    msg_overhead = len(messages) * 6 if isinstance(messages, list) else 0
    return char_est + msg_overhead


def extract_reported_usage(response: dict[str, Any] | None) -> tuple[int | None, int | None, int | None, dict[str, Any]]:
    """Extract provider-reported token usage without inventing counts or double-counting reasoning tokens."""
    if not isinstance(response, dict):
        return None, None, None, {}
    usage = response.get("usage")
    if not isinstance(usage, dict):
        return None, None, None, {}
    prompt = usage.get("prompt_tokens")
    completion = usage.get("completion_tokens")
    total = usage.get("total_tokens")
    if prompt is None or completion is None:
        return None, None, None, dict(usage)
    prompt_i = int(prompt)
    completion_i = int(completion)
    # Preserve provider total_tokens when provided (includes reasoning/thinking tokens on providers that bill them inside total).
    total_i = int(total) if total is not None else prompt_i + completion_i
    return max(0, prompt_i), max(0, completion_i), max(0, total_i), dict(usage)


@dataclass
class RateLimitResult:
    allowed: bool
    remaining: int
    retry_after_seconds: int


@dataclass
class BudgetReservationHandle:
    idempotency_key: str
    request_id: str
    team_id: uuid.UUID
    budget_period: str
    reserved_input_tokens: int
    reserved_output_tokens: int
    reserved_micro_inr: int
    provider: str
    model: str
    attempt_type: str


class RedisBudgetLimiter:
    """Distributed RPM limiter and atomic budget coordinator backed by Redis."""

    def __init__(
        self,
        redis: Redis,
        *,
        namespace: str = "tomato:gov",
        ttl_seconds: int = 45 * 86400,
    ) -> None:
        self.redis = redis
        self.namespace = namespace
        self.ttl_seconds = ttl_seconds

    def _rpm_key(self, api_key_id: str) -> str:
        return f"{self.namespace}:rpm:key:{api_key_id}"

    def _budget_key(self, team_id: str, period: str) -> str:
        return f"{self.namespace}:budget:{team_id}:{period}"

    async def check_rpm(self, api_key_id: uuid.UUID | str, rpm_limit: int | None) -> RateLimitResult:
        if rpm_limit is None:
            return RateLimitResult(allowed=True, remaining=-1, retry_after_seconds=0)
        if rpm_limit <= 0:
            return RateLimitResult(allowed=False, remaining=0, retry_after_seconds=60)
        now_ms = int(time.time() * 1000)
        member = f"{now_ms}-{uuid.uuid4().hex[:12]}"
        result = await self.redis.eval(
            _RPM_SCRIPT,
            1,
            self._rpm_key(str(api_key_id)),
            now_ms,
            60_000,
            rpm_limit,
            member,
        )
        allowed = bool(int(result[0]))
        remaining = int(result[1])
        retry_after_s = max(1, math.ceil(int(result[2]) / 1000)) if not allowed else 0
        return RateLimitResult(allowed=allowed, remaining=remaining, retry_after_seconds=retry_after_s)

    async def ensure_hydrated(
        self,
        session: AsyncSession,
        team_id: uuid.UUID,
        period: str,
    ) -> None:
        key = self._budget_key(str(team_id), period)
        if await self.redis.hget(key, "initialized") == "1":
            return
        spent_row = (
            await session.execute(
                select(
                    func.coalesce(func.sum(UsageLedger.reference_cost_micro_inr), 0),
                    func.coalesce(func.sum(UsageLedger.total_tokens), 0),
                ).where(
                    UsageLedger.team_id == team_id,
                    UsageLedger.budget_period == period,
                    UsageLedger.usage_status == "reported",
                )
            )
        ).one()
        hold_row = (
            await session.execute(
                select(
                    func.coalesce(func.sum(UsageReservation.reserved_micro_inr), 0),
                    func.coalesce(
                        func.sum(
                            UsageReservation.reserved_input_tokens
                            + UsageReservation.reserved_output_tokens
                        ),
                        0,
                    ),
                ).where(
                    UsageReservation.team_id == team_id,
                    UsageReservation.budget_period == period,
                    UsageReservation.status.in_(["reserved", "conservative_hold"]),
                )
            )
        ).one()
        pipe = self.redis.pipeline(transaction=True)
        pipe.hsetnx(key, "spent_micro_inr", int(spent_row[0] or 0))
        pipe.hsetnx(key, "spent_tokens", int(spent_row[1] or 0))
        pipe.hsetnx(key, "conservative_hold_micro_inr", int(hold_row[0] or 0))
        pipe.hsetnx(key, "conservative_hold_tokens", int(hold_row[1] or 0))
        pipe.hsetnx(key, "reserved_micro_inr", 0)
        pipe.hsetnx(key, "reserved_tokens", 0)
        pipe.hset(key, "initialized", "1")
        pipe.expire(key, self.ttl_seconds)
        await pipe.execute()

    async def reserve(
        self,
        *,
        team_id: uuid.UUID,
        period: str,
        reserve_micro_inr: int,
        reserve_tokens: int,
        budget_micro_inr: int | None,
        token_budget: int | None,
    ) -> tuple[bool, str]:
        result = await self.redis.eval(
            _RESERVE_BUDGET_SCRIPT,
            1,
            self._budget_key(str(team_id), period),
            max(0, reserve_micro_inr),
            max(0, reserve_tokens),
            -1 if budget_micro_inr is None else max(0, budget_micro_inr),
            -1 if token_budget is None else max(0, token_budget),
            self.ttl_seconds,
        )
        return bool(int(result[0])), str(result[1])

    async def finalize(
        self,
        *,
        team_id: uuid.UUID,
        period: str,
        mode: str,
        reserved_micro_inr: int,
        reserved_tokens: int,
        actual_micro_inr: int = 0,
        actual_tokens: int = 0,
    ) -> None:
        await self.redis.eval(
            _RECONCILE_BUDGET_SCRIPT,
            1,
            self._budget_key(str(team_id), period),
            mode,
            max(0, reserved_micro_inr),
            max(0, reserved_tokens),
            max(0, actual_micro_inr),
            max(0, actual_tokens),
            self.ttl_seconds,
        )

    async def snapshot(self, team_id: uuid.UUID, period: str) -> dict[str, int]:
        values = await self.redis.hgetall(self._budget_key(str(team_id), period))
        return {
            "spent_micro_inr": int(values.get("spent_micro_inr", 0)),
            "reserved_micro_inr": int(values.get("reserved_micro_inr", 0)),
            "conservative_hold_micro_inr": int(values.get("conservative_hold_micro_inr", 0)),
            "spent_tokens": int(values.get("spent_tokens", 0)),
            "reserved_tokens": int(values.get("reserved_tokens", 0)),
            "conservative_hold_tokens": int(values.get("conservative_hold_tokens", 0)),
        }

    async def close(self) -> None:
        await self.redis.aclose()


async def create_redis_budget_limiter(redis_url: str) -> RedisBudgetLimiter:
    redis = Redis.from_url(redis_url, decode_responses=True)
    await redis.ping()
    return RedisBudgetLimiter(redis)


async def persist_reservation(
    session: AsyncSession,
    handle: BudgetReservationHandle,
) -> None:
    session.add(
        UsageReservation(
            idempotency_key=handle.idempotency_key,
            request_id=handle.request_id,
            team_id=handle.team_id,
            budget_period=handle.budget_period,
            attempt_type=handle.attempt_type,
            provider=handle.provider,
            model=handle.model,
            reserved_input_tokens=handle.reserved_input_tokens,
            reserved_output_tokens=handle.reserved_output_tokens,
            reserved_micro_inr=handle.reserved_micro_inr,
            status="reserved",
        )
    )
    await session.commit()


async def reconcile_reservation_and_ledger(
    session: AsyncSession,
    limiter: RedisBudgetLimiter,
    handle: BudgetReservationHandle,
    *,
    api_key_id: uuid.UUID | None,
    usage_status: str,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    total_tokens: int | None = None,
    usage_details: dict[str, Any] | None = None,
    reference_cost_micro_inr: int | None = None,
    cost_basis: str = "unknown",
    price_source: str | None = None,
    price_as_of: str | None = None,
) -> None:
    """Idempotently update reservation and insert ledger record independently of tracing."""
    existing_ledger = await session.scalar(
        select(UsageLedger).where(UsageLedger.idempotency_key == handle.idempotency_key)
    )
    if existing_ledger is not None:
        return

    reservation = await session.scalar(
        select(UsageReservation).where(UsageReservation.idempotency_key == handle.idempotency_key)
    )
    reserved_tokens = handle.reserved_input_tokens + handle.reserved_output_tokens

    if usage_status == "reported":
        new_status = "reconciled"
        redis_mode = "reconcile"
        act_inr = reference_cost_micro_inr or 0
        act_tok = total_tokens or 0
    elif usage_status == "failed_no_charge":
        new_status = "released"
        redis_mode = "release"
        act_inr = 0
        act_tok = 0
    else:
        new_status = "conservative_hold"
        redis_mode = "hold"
        act_inr = 0
        act_tok = 0

    if reservation is not None:
        reservation.status = new_status
        reservation.actual_input_tokens = input_tokens
        reservation.actual_output_tokens = output_tokens
        reservation.actual_micro_inr = reference_cost_micro_inr

    session.add(
        UsageLedger(
            idempotency_key=handle.idempotency_key,
            request_id=handle.request_id,
            team_id=handle.team_id,
            api_key_id=api_key_id,
            budget_period=handle.budget_period,
            attempt_type=handle.attempt_type,
            provider=handle.provider,
            model=handle.model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
            usage_details=usage_details or {},
            usage_status=usage_status,
            reference_cost_micro_inr=reference_cost_micro_inr,
            actual_billed_cost_micro_inr=None,
            cost_basis=cost_basis,
            price_source=price_source,
            price_as_of=price_as_of,
        )
    )
    await session.commit()

    await limiter.finalize(
        team_id=handle.team_id,
        period=handle.budget_period,
        mode=redis_mode,
        reserved_micro_inr=handle.reserved_micro_inr,
        reserved_tokens=reserved_tokens,
        actual_micro_inr=act_inr,
        actual_tokens=act_tok,
    )
