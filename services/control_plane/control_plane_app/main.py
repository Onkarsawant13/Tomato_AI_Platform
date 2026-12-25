from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from sqlalchemy import text

from tomato_shared.budgets import create_redis_budget_limiter
from tomato_shared.db import SessionFactory, engine
from tomato_shared.settings import get_settings
from control_plane_app.routes import router as control_plane_router
from gateway_app.resilience import create_redis_resilience


@asynccontextmanager
async def lifespan(app: FastAPI):
    resilience = None
    budget_limiter = None
    try:
        settings = get_settings()
        resilience = await create_redis_resilience(
            settings.redis_url,
            threshold=settings.circuit_breaker_failure_threshold,
            cooldown_seconds=settings.circuit_breaker_cooldown_seconds,
            half_open_probes=settings.circuit_breaker_half_open_probes,
        )
        budget_limiter = await create_redis_budget_limiter(settings.redis_url)
        app.state.resilience = resilience
        app.state.budget_limiter = budget_limiter
        yield
    finally:
        if budget_limiter is not None:
            await budget_limiter.close()
        if resilience is not None:
            await resilience.close()
        await engine.dispose()


app = FastAPI(title="Tomato Control Plane", version="0.1.0", lifespan=lifespan)
app.include_router(control_plane_router)


@app.get("/healthz")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz")
async def readiness() -> dict[str, str]:
    try:
        async with SessionFactory() as session:
            await session.execute(text("SELECT 1"))
    except Exception as exc:
        raise HTTPException(status_code=503, detail="database unavailable") from exc
    return {"status": "ready"}
