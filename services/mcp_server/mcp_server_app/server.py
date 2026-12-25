"""Authenticated read-only MCP analytics server.

Tools (read-only, zero mutations):
- get_team_spend
- get_top_spending_teams
- get_provider_health
- get_gateway_metrics
- search_traces
"""

from __future__ import annotations

import hmac
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from tomato_shared.budgets import micro_inr_to_inr_str
from tomato_shared.db import engine, get_session
from tomato_shared.models import ApiKey, Team, TraceRecord, UsageLedger
from tomato_shared.security import hash_api_key
from tomato_shared.settings import get_settings
from tomato_shared.tracing import compute_percentile

TOOL_SPECS = [
    {"name": "get_team_spend", "description": "Get reference INR spend and tokens for a team.", "read_only": True},
    {"name": "get_top_spending_teams", "description": "Rank teams by reference INR spend in a lookback window (admin only).", "read_only": True},
    {"name": "get_provider_health", "description": "Read observed provider availability and circuit states.", "read_only": True},
    {"name": "get_gateway_metrics", "description": "Compute request volume, p50/p95 latency, error rate, and fallback rate.", "read_only": True},
    {"name": "search_traces", "description": "Search redacted request traces scoped by authorization.", "read_only": True},
]


class AuthPrincipal(BaseModel):
    is_admin: bool
    team_id: str | None = None


class ToolCallRequest(BaseModel):
    arguments: dict[str, Any] = {}


async def authenticate_mcp(
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> AuthPrincipal:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Bearer authentication required")
    supplied = authorization[7:].strip()
    settings = get_settings()
    expected_admin = settings.admin_api_key or ""
    if expected_admin and hmac.compare_digest(supplied, expected_admin):
        return AuthPrincipal(is_admin=True, team_id=None)
    digest = hash_api_key(supplied, settings.api_key_pepper)
    key_row = await session.scalar(
        select(ApiKey).where(ApiKey.key_hash == digest, ApiKey.revoked.is_(False))
    )
    if key_row is None:
        raise HTTPException(status_code=401, detail="Invalid credentials")
    return AuthPrincipal(is_admin=False, team_id=str(key_row.team_id))


async def call_get_team_spend(
    session: AsyncSession, principal: AuthPrincipal, args: dict[str, Any]
) -> dict[str, Any]:
    raw_team_id = args.get("team_id") or principal.team_id
    if not raw_team_id:
        raise HTTPException(status_code=400, detail="team_id is required")
    if not principal.is_admin and str(raw_team_id) != principal.team_id:
        raise HTTPException(status_code=403, detail="Cross-team access forbidden")
    team_uuid = uuid.UUID(str(raw_team_id))
    days = max(1, min(int(args.get("days", 30)), 365))
    since = datetime.now(timezone.utc) - timedelta(days=days)
    row = (
        await session.execute(
            select(
                func.coalesce(func.sum(UsageLedger.reference_cost_micro_inr), 0),
                func.coalesce(func.sum(UsageLedger.input_tokens), 0),
                func.coalesce(func.sum(UsageLedger.output_tokens), 0),
            ).where(
                UsageLedger.team_id == team_uuid,
                UsageLedger.usage_status == "reported",
                UsageLedger.created_at >= since,
            )
        )
    ).one()
    return {
        "team_id": str(team_uuid),
        "days": days,
        "reference_spend_inr": micro_inr_to_inr_str(int(row[0])),
        "input_tokens": int(row[1]),
        "output_tokens": int(row[2]),
        "cost_basis": "reference",
    }


async def call_get_top_spending_teams(
    session: AsyncSession, principal: AuthPrincipal, args: dict[str, Any]
) -> dict[str, Any]:
    if not principal.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    days = max(1, min(int(args.get("days", 1)), 90))
    limit = max(1, min(int(args.get("limit", 10)), 50))
    since = datetime.now(timezone.utc) - timedelta(days=days)
    rows = (
        await session.execute(
            select(
                UsageLedger.team_id,
                Team.name,
                func.coalesce(func.sum(UsageLedger.reference_cost_micro_inr), 0).label("spend"),
                func.coalesce(func.sum(UsageLedger.total_tokens), 0).label("tokens"),
            )
            .join(Team, Team.id == UsageLedger.team_id)
            .where(UsageLedger.usage_status == "reported", UsageLedger.created_at >= since)
            .group_by(UsageLedger.team_id, Team.name)
            .order_by(desc("spend"))
            .limit(limit)
        )
    ).all()
    return {
        "days": days,
        "teams": [
            {
                "team_id": str(r[0]),
                "team_name": r[1],
                "reference_spend_inr": micro_inr_to_inr_str(int(r[2])),
                "total_tokens": int(r[3]),
                "cost_basis": "reference",
            }
            for r in rows
        ],
    }


async def call_get_provider_health(
    session: AsyncSession, principal: AuthPrincipal, args: dict[str, Any]
) -> dict[str, Any]:
    stmt = (
        select(
            TraceRecord.provider,
            func.count(TraceRecord.id),
            func.avg(TraceRecord.total_latency_ms),
        )
        .where(TraceRecord.provider.is_not(None))
        .group_by(TraceRecord.provider)
    )
    if not principal.is_admin and principal.team_id:
        stmt = stmt.where(TraceRecord.team_id == uuid.UUID(principal.team_id))
    rows = (await session.execute(stmt)).all()
    return {
        "providers": [
            {
                "provider": r[0],
                "observed_requests": int(r[1]),
                "avg_latency_ms": float(r[2]) if r[2] is not None else None,
            }
            for r in rows
        ]
    }


async def call_get_gateway_metrics(
    session: AsyncSession, principal: AuthPrincipal, args: dict[str, Any]
) -> dict[str, Any]:
    stmt = select(TraceRecord)
    if not principal.is_admin and principal.team_id:
        stmt = stmt.where(TraceRecord.team_id == uuid.UUID(principal.team_id))
    traces = (await session.scalars(stmt.order_by(desc(TraceRecord.created_at)).limit(500))).all()
    total = len(traces)
    lats = [t.total_latency_ms for t in traces if t.total_latency_ms is not None]
    errors = sum(1 for t in traces if t.status_code >= 400)
    fallbacks = sum(1 for t in traces if t.fallback_used)
    return {
        "total_requests": total,
        "error_rate": (errors / total) if total > 0 else 0.0,
        "fallback_rate": (fallbacks / total) if total > 0 else 0.0,
        "p50_latency_ms": compute_percentile(lats, 50),
        "p95_latency_ms": compute_percentile(lats, 95),
    }


async def call_search_traces(
    session: AsyncSession, principal: AuthPrincipal, args: dict[str, Any]
) -> dict[str, Any]:
    stmt = select(TraceRecord)
    if not principal.is_admin and principal.team_id:
        stmt = stmt.where(TraceRecord.team_id == uuid.UUID(principal.team_id))
    elif args.get("team_id"):
        stmt = stmt.where(TraceRecord.team_id == uuid.UUID(str(args["team_id"])))
    if args.get("status"):
        stmt = stmt.where(TraceRecord.status == str(args["status"]))
    if args.get("provider"):
        stmt = stmt.where(TraceRecord.provider == str(args["provider"]))
    limit = max(1, min(int(args.get("limit", 20)), 100))
    rows = (await session.scalars(stmt.order_by(desc(TraceRecord.created_at)).limit(limit))).all()
    return {
        "traces": [
            {
                "request_id": r.request_id,
                "team_id": str(r.team_id) if r.team_id else None,
                "provider": r.provider,
                "model": r.model,
                "status": r.status,
                "status_code": r.status_code,
                "total_latency_ms": r.total_latency_ms,
                "reference_cost_inr": micro_inr_to_inr_str(r.reference_cost_micro_inr),
                "prompt_version": r.prompt_version,
            }
            for r in rows
        ]
    }


TOOL_HANDLERS = {
    "get_team_spend": call_get_team_spend,
    "get_top_spending_teams": call_get_top_spending_teams,
    "get_provider_health": call_get_provider_health,
    "get_gateway_metrics": call_get_gateway_metrics,
    "search_traces": call_search_traces,
}


@asynccontextmanager
async def lifespan(_: FastAPI):
    try:
        yield
    finally:
        await engine.dispose()


app = FastAPI(title="Tomato MCP Analytics Server", version="0.1.0", lifespan=lifespan)


@app.get("/healthz")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/tools")
async def list_tools(principal: AuthPrincipal = Depends(authenticate_mcp)) -> dict[str, Any]:
    tools = [t for t in TOOL_SPECS if principal.is_admin or t["name"] != "get_top_spending_teams"]
    return {"tools": tools}


@app.post("/tools/{tool_name}")
async def invoke_tool(
    tool_name: str,
    body: ToolCallRequest,
    principal: AuthPrincipal = Depends(authenticate_mcp),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    handler = TOOL_HANDLERS.get(tool_name)
    if handler is None:
        raise HTTPException(status_code=404, detail=f"Unknown MCP tool: {tool_name}")
    return await handler(session, principal, body.arguments)
