"""FastAPI service for the Tomato LangGraph refund-resolution reference agent.

Contains NO direct Gemini or Groq credentials — calls LLMs solely through Tomato Gateway.
"""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import Depends, FastAPI, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from refund_agent_app.agent import run_refund_agent
from tomato_shared.budgets import micro_inr_to_inr_str
from tomato_shared.db import engine, get_session
from tomato_shared.models import MockOrder


class AgentChatRequest(BaseModel):
    customer_id: str = Field(default="cust_asha", min_length=1, max_length=64)
    message: str = Field(min_length=1, max_length=4000)
    history: list[dict[str, Any]] = Field(default_factory=list, max_length=30)
    confirmed: bool = False
    model: str = "auto"
    prompt_slug: str | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.http = httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=5.0))
    try:
        yield
    finally:
        await app.state.http.aclose()
        await engine.dispose()


app = FastAPI(title="Tomato Refund Agent", version="0.1.0", lifespan=lifespan)


@app.get("/healthz")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/agent/orders")
async def list_customer_orders(
    customer_id: str = Query(default="cust_asha"),
    session: AsyncSession = Depends(get_session),
) -> dict[str, list[dict[str, Any]]]:
    rows = (
        await session.scalars(
            select(MockOrder).where(MockOrder.customer_id == customer_id).order_by(MockOrder.order_code)
        )
    ).all()
    return {
        "orders": [
            {
                "order_code": r.order_code,
                "customer_id": r.customer_id,
                "item_summary": r.item_summary,
                "amount_inr": micro_inr_to_inr_str(r.amount_micro_inr),
                "status": r.status,
                "delivered_at": r.delivered_at.isoformat() if r.delivered_at else None,
            }
            for r in rows
        ]
    }


@app.post("/api/agent/chat")
async def agent_chat(
    body: AgentChatRequest,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    gateway_url = os.getenv("GATEWAY_INTERNAL_URL", "http://gateway:8000")
    gateway_key = os.getenv("TOMATO_AGENT_API_KEY", "")
    if not gateway_key:
        raise HTTPException(
            status_code=503,
            detail="TOMATO_AGENT_API_KEY is not configured for the refund agent",
        )
    return await run_refund_agent(
        session=session,
        http_client=app.state.http,
        gateway_base_url=gateway_url,
        gateway_api_key=gateway_key,
        customer_id=body.customer_id,
        user_message=body.message,
        conversation_history=body.history,
        explicit_confirmed=body.confirmed,
        model=body.model,
        prompt_slug=body.prompt_slug,
    )
