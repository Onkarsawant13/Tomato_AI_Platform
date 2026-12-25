import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from control_plane_app.main import app as control_plane_app
from gateway_app.main import app as gateway_app
from tomato_shared.db import get_session
from tomato_shared.models import Base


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
    async with (
        AsyncClient(transport=ASGITransport(app=control_plane_app), base_url="http://control") as control,
        AsyncClient(transport=ASGITransport(app=gateway_app), base_url="http://gateway") as gateway,
    ):
        yield control, gateway, test_sessions
    control_plane_app.dependency_overrides.clear()
    gateway_app.dependency_overrides.clear()
    await test_engine.dispose()
