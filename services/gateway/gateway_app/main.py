from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from sqlalchemy import text

from tomato_shared.db import SessionFactory, engine
from gateway_app.provider_registry import ProviderRegistry


providers = ProviderRegistry()


@asynccontextmanager
async def lifespan(_: FastAPI):
    await providers.open()
    yield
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
