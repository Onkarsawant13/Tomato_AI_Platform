import time

import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from control_plane_app.main import app as control_plane_app
from gateway_app.main import app as gateway_app
from tomato_shared.budgets import RateLimitResult
from tomato_shared.db import get_session
from tomato_shared.models import Base


class TestBudgetLimiter:
    def __init__(self):
        self.rpm_events = {}
        self.budgets = {}
        self.hydrated = set()

    async def check_rpm(self, api_key_id, rpm_limit):
        if rpm_limit is None:
            return RateLimitResult(allowed=True, remaining=-1, retry_after_seconds=0)
        if rpm_limit <= 0:
            return RateLimitResult(allowed=False, remaining=0, retry_after_seconds=60)
        now = time.monotonic()
        key = str(api_key_id)
        events = [t for t in self.rpm_events.get(key, []) if now - t < 60.0]
        if len(events) >= rpm_limit:
            retry_after = max(1, int(60.0 - (now - events[0])) + 1)
            self.rpm_events[key] = events
            return RateLimitResult(allowed=False, remaining=0, retry_after_seconds=retry_after)
        events.append(now)
        self.rpm_events[key] = events
        return RateLimitResult(allowed=True, remaining=rpm_limit - len(events), retry_after_seconds=0)

    async def ensure_hydrated(self, session, team_id, period):
        key = (str(team_id), period)
        if key in self.hydrated:
            return
        self.budgets.setdefault(
            key,
            {
                "spent_micro_inr": 0,
                "reserved_micro_inr": 0,
                "conservative_hold_micro_inr": 0,
                "spent_tokens": 0,
                "reserved_tokens": 0,
                "conservative_hold_tokens": 0,
            },
        )
        self.hydrated.add(key)

    async def reserve(
        self,
        *,
        team_id,
        period,
        reserve_micro_inr,
        reserve_tokens,
        budget_micro_inr,
        token_budget,
    ):
        key = (str(team_id), period)
        bucket = self.budgets.setdefault(
            key,
            {
                "spent_micro_inr": 0,
                "reserved_micro_inr": 0,
                "conservative_hold_micro_inr": 0,
                "spent_tokens": 0,
                "reserved_tokens": 0,
                "conservative_hold_tokens": 0,
            },
        )
        used_inr = (
            bucket["spent_micro_inr"]
            + bucket["reserved_micro_inr"]
            + bucket["conservative_hold_micro_inr"]
        )
        used_tok = (
            bucket["spent_tokens"]
            + bucket["reserved_tokens"]
            + bucket["conservative_hold_tokens"]
        )
        if budget_micro_inr is not None and used_inr + reserve_micro_inr > budget_micro_inr:
            return False, "inr_budget_exceeded"
        if token_budget is not None and used_tok + reserve_tokens > token_budget:
            return False, "token_budget_exceeded"
        bucket["reserved_micro_inr"] += reserve_micro_inr
        bucket["reserved_tokens"] += reserve_tokens
        return True, "ok"

    async def finalize(
        self,
        *,
        team_id,
        period,
        mode,
        reserved_micro_inr,
        reserved_tokens,
        actual_micro_inr=0,
        actual_tokens=0,
    ):
        key = (str(team_id), period)
        bucket = self.budgets.setdefault(
            key,
            {
                "spent_micro_inr": 0,
                "reserved_micro_inr": 0,
                "conservative_hold_micro_inr": 0,
                "spent_tokens": 0,
                "reserved_tokens": 0,
                "conservative_hold_tokens": 0,
            },
        )
        bucket["reserved_micro_inr"] = max(0, bucket["reserved_micro_inr"] - reserved_micro_inr)
        bucket["reserved_tokens"] = max(0, bucket["reserved_tokens"] - reserved_tokens)
        if mode == "reconcile":
            bucket["spent_micro_inr"] += actual_micro_inr
            bucket["spent_tokens"] += actual_tokens
        elif mode == "hold":
            bucket["conservative_hold_micro_inr"] += reserved_micro_inr
            bucket["conservative_hold_tokens"] += reserved_tokens

    async def snapshot(self, team_id, period):
        return dict(
            self.budgets.get(
                (str(team_id), period),
                {
                    "spent_micro_inr": 0,
                    "reserved_micro_inr": 0,
                    "conservative_hold_micro_inr": 0,
                    "spent_tokens": 0,
                    "reserved_tokens": 0,
                    "conservative_hold_tokens": 0,
                },
            )
        )


class TestResilience:
    def __init__(self):
        self.states = {}
        self.failure_counts = {}
        self.fallback_counts = {}

    async def acquire(self, provider):
        state = self.states.get(provider, "CLOSED")
        return state != "OPEN", state

    async def record_success(self, provider, _latency_ms):
        self.states[provider] = "CLOSED"
        self.failure_counts[provider] = 0

    async def record_failure(self, provider, _latency_ms=0):
        count = self.failure_counts.get(provider, 0) + 1
        self.failure_counts[provider] = count
        if count >= 3:
            self.states[provider] = "OPEN"

    async def record_fallback(self, provider):
        self.fallback_counts[provider] = self.fallback_counts.get(provider, 0) + 1

    async def circuit_state(self, provider):
        return self.states.get(provider, "CLOSED")

    async def snapshot(self, providers):
        return {
            provider: {
                "availability": "unknown",
                "circuit_state": self.states.get(provider, "CLOSED"),
                "observed_latency_ms": None,
                "failure_count": self.failure_counts.get(provider, 0),
                "fallback_count": self.fallback_counts.get(provider, 0),
            }
            for provider in providers
        }


@pytest_asyncio.fixture
async def clients():
    test_engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with test_engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    test_sessions = async_sessionmaker(test_engine, expire_on_commit=False)

    async def override_session():
        async with test_sessions() as session:
            yield session

    control_plane_app.dependency_overrides[get_session] = override_session
    gateway_app.dependency_overrides[get_session] = override_session
    gateway_app.state.resilience = TestResilience()
    control_plane_app.state.resilience = gateway_app.state.resilience
    gateway_app.state.budget_limiter = TestBudgetLimiter()
    control_plane_app.state.budget_limiter = gateway_app.state.budget_limiter
    gateway_app.state.embedder = None
    from tomato_shared.tracing import TracePublisher

    gateway_app.state.trace_publisher = TracePublisher(redis=None, max_queue_size=512)
    async with (
        AsyncClient(transport=ASGITransport(app=control_plane_app), base_url="http://control") as control,
        AsyncClient(transport=ASGITransport(app=gateway_app), base_url="http://gateway") as gateway,
    ):
        yield control, gateway, test_sessions
    control_plane_app.dependency_overrides.clear()
    gateway_app.dependency_overrides.clear()
    await test_engine.dispose()
