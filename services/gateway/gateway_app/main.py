from contextlib import asynccontextmanager
import logging

from fastapi import FastAPI, HTTPException
from sqlalchemy import text

from tomato_shared.budgets import create_redis_budget_limiter
from tomato_shared.db import SessionFactory, engine
from tomato_shared.embeddings import LocalSentenceTransformer
from tomato_shared.settings import get_settings
from gateway_app.provider_registry import ProviderRegistry
from gateway_app.resilience import create_redis_resilience

logger = logging.getLogger(__name__)
providers = ProviderRegistry()


@asynccontextmanager
async def lifespan(_: FastAPI):
    await providers.open()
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
        embedder = None
        if settings.cache_enabled:
            try:
                embedder = LocalSentenceTransformer(settings.embeddings_model_path)
            except Exception as exc:
                logger.warning("Local semantic embedder unavailable (%s); using exact cache only", exc)
        app.state.resilience = resilience
        app.state.budget_limiter = budget_limiter
        app.state.embedder = embedder
        yield
    finally:
        if budget_limiter is not None:
            await budget_limiter.close()
        if resilience is not None:
            await resilience.close()
        await providers.close()
        await engine.dispose()


app = FastAPI(title="Tomato Gateway", version="0.1.0", lifespan=lifespan)
app.state.providers = providers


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


@app.get("/api/health")
async def api_health() -> dict[str, str]:
    return {"status": "ok"}


from gateway_app.routes import APIError, api_error_handler, router as gateway_router

app.add_exception_handler(APIError, api_error_handler)
app.include_router(gateway_router)
