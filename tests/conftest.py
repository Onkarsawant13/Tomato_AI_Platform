import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from control_plane_app.main import app as control_plane_app
from gateway_app.main import app as gateway_app
from tomato_shared.db import get_session
from tomato_shared.models import Base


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
    async with (
        AsyncClient(transport=ASGITransport(app=control_plane_app), base_url="http://control") as control,
        AsyncClient(transport=ASGITransport(app=gateway_app), base_url="http://gateway") as gateway,
    ):
        yield control, gateway, test_sessions
    control_plane_app.dependency_overrides.clear()
    gateway_app.dependency_overrides.clear()
    await test_engine.dispose()
