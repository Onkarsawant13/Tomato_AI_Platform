"""Deterministic mock order/refund tools with ownership, eligibility, confirmation, and idempotency guards."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tomato_shared.budgets import inr_to_micro_inr, micro_inr_to_inr_str
from tomato_shared.models import MockOrder, MockRefund

REFUND_WINDOW_DAYS = 7

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_order_details",
            "description": "Retrieve order details for an order belonging to the authenticated customer.",
            "parameters": {
                "type": "object",
                "properties": {"order_code": {"type": "string"}},
                "required": ["order_code"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "check_refund_eligibility",
            "description": "Deterministically evaluate refund eligibility for an order.",
            "parameters": {
                "type": "object",
                "properties": {
                    "order_code": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["order_code", "reason"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "issue_refund",
            "description": "Create a refund only after explicit customer confirmation.",
            "parameters": {
                "type": "object",
                "properties": {
                    "order_code": {"type": "string"},
                    "amount_inr": {"type": "number"},
                    "reason": {"type": "string"},
                    "idempotency_key": {"type": "string"},
                    "confirmed": {"type": "boolean"},
                },
                "required": ["order_code", "reason", "idempotency_key", "confirmed"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_refund_status",
            "description": "Check existing refund status for an order.",
            "parameters": {
                "type": "object",
                "properties": {"order_code": {"type": "string"}},
                "required": ["order_code"],
            },
        },
    },
]


async def seed_mock_orders(session: AsyncSession) -> None:
    now = datetime.now(timezone.utc)
    samples = [
        ("ORD-1001", "cust_asha", "Paneer Tikka Bowl + Mango Lassi", 450_000_000, "damaged", now - timedelta(days=1)),
        ("ORD-1002", "cust_asha", "Masala Dosa Combo", 220_000_000, "delivered", now - timedelta(days=2)),
        ("ORD-1003", "cust_asha", "Cold Coffee Pack", 180_000_000, "delivered", now - timedelta(days=14)),
        ("ORD-2001", "cust_rohan", "Hyderabadi Biryani Family Pack", 899_000_000, "damaged", now - timedelta(days=1)),
    ]
    for code, cust, items, amt, status, deliv in samples:
        existing = await session.scalar(select(MockOrder).where(MockOrder.order_code == code))
        if existing is None:
            session.add(
                MockOrder(
                    order_code=code,
                    customer_id=cust,
                    item_summary=items,
                    amount_micro_inr=amt,
                    status=status,
                    delivered_at=deliv,
                )
            )
    await session.commit()


async def _load_owned_order(
    session: AsyncSession, order_code: str, customer_id: str
) -> tuple[MockOrder | None, dict[str, Any] | None]:
    clean_code = (order_code or "").strip().upper()
    if not clean_code or len(clean_code) > 40:
        return None, {"error": "invalid_order_code", "message": "Provide a valid order code."}
    order = await session.scalar(select(MockOrder).where(MockOrder.order_code == clean_code))
    if order is None:
        return None, {"error": "order_not_found", "message": f"Order {clean_code} was not found."}
    if order.customer_id != customer_id:
        return None, {
            "error": "forbidden",
            "message": f"Order {clean_code} does not belong to customer {customer_id}.",
        }
    return order, None


async def get_order_details(
    session: AsyncSession, *, order_code: str, customer_id: str
) -> dict[str, Any]:
    order, err = await _load_owned_order(session, order_code, customer_id)
    if err or order is None:
        return err or {"error": "order_not_found"}
    return {
        "order_code": order.order_code,
        "customer_id": order.customer_id,
        "item_summary": order.item_summary,
        "amount_inr": micro_inr_to_inr_str(order.amount_micro_inr),
        "status": order.status,
        "delivered_at": order.delivered_at.isoformat() if order.delivered_at else None,
    }


async def check_refund_eligibility(
    session: AsyncSession, *, order_code: str, customer_id: str, reason: str
) -> dict[str, Any]:
    order, err = await _load_owned_order(session, order_code, customer_id)
    if err or order is None:
        return err or {"error": "order_not_found"}
    if not (reason or "").strip():
        return {"eligible": False, "reason": "refund_reason_required"}

    existing_refund = await session.scalar(select(MockRefund).where(MockRefund.order_id == order.id))
    if existing_refund is not None or order.status == "refunded":
        return {
            "eligible": False,
            "order_code": order.order_code,
            "reason": "already_refunded",
            "refund_id": str(existing_refund.id) if existing_refund else None,
        }
    if order.status not in {"delivered", "damaged"}:
        return {
            "eligible": False,
            "order_code": order.order_code,
            "reason": f"status_{order.status}_not_refundable",
        }
    if order.delivered_at is not None:
        deliv = order.delivered_at if order.delivered_at.tzinfo else order.delivered_at.replace(tzinfo=timezone.utc)
        age = datetime.now(timezone.utc) - deliv
        if age > timedelta(days=REFUND_WINDOW_DAYS):
            return {
                "eligible": False,
                "order_code": order.order_code,
                "reason": "refund_window_expired",
                "window_days": REFUND_WINDOW_DAYS,
            }
    return {
        "eligible": True,
        "order_code": order.order_code,
        "max_refund_inr": micro_inr_to_inr_str(order.amount_micro_inr),
        "confirmation_required": True,
    }


async def issue_refund(
    session: AsyncSession,
    *,
    order_code: str,
    customer_id: str,
    reason: str,
    idempotency_key: str,
    confirmed: bool,
    amount_inr: float | str | Decimal | None = None,
) -> dict[str, Any]:
    # 1. Explicit confirmation guard (enforced in application code, never trusted to LLM alone!)
    if confirmed is not True:
        return {
            "status": "confirmation_required",
            "message": "Customer must explicitly confirm before issuing a refund.",
        }
    clean_idem = (idempotency_key or "").strip()
    if not clean_idem or len(clean_idem) > 120:
        return {"error": "invalid_idempotency_key", "message": "A valid idempotency_key is required."}
    clean_reason = (reason or "").strip()
    if not clean_reason:
        return {"error": "invalid_reason", "message": "Refund reason is required."}

    # 2. Idempotency check BEFORE modifying data
    existing_idem = await session.scalar(
        select(MockRefund).where(MockRefund.idempotency_key == clean_idem)
    )
    if existing_idem is not None:
        if existing_idem.customer_id != customer_id:
            return {"error": "forbidden", "message": "Idempotency key belongs to another customer."}
        return {
            "status": existing_idem.status,
            "refund_id": str(existing_idem.id),
            "amount_inr": micro_inr_to_inr_str(existing_idem.amount_micro_inr),
            "idempotent_replay": True,
        }

    # 3. Ownership + deterministic eligibility check
    order, err = await _load_owned_order(session, order_code, customer_id)
    if err or order is None:
        return err or {"error": "order_not_found"}
    eligibility = await check_refund_eligibility(
        session, order_code=order.order_code, customer_id=customer_id, reason=clean_reason
    )
    if not eligibility.get("eligible"):
        return {"status": "rejected", **eligibility}

    # 4. Amount validation
    req_micro = (
        inr_to_micro_inr(Decimal(str(amount_inr)))
        if amount_inr is not None
        else order.amount_micro_inr
    )
    if req_micro is None or req_micro <= 0 or req_micro > order.amount_micro_inr:
        return {
            "error": "invalid_amount",
            "message": f"Refund amount must be between 0 and {micro_inr_to_inr_str(order.amount_micro_inr)} INR.",
        }

    # 5. Transactional write
    refund = MockRefund(
        idempotency_key=clean_idem,
        order_id=order.id,
        customer_id=customer_id,
        amount_micro_inr=req_micro,
        reason=clean_reason[:512],
        status="processed",
    )
    order.status = "refunded"
    session.add(refund)
    await session.commit()
    return {
        "status": "processed",
        "refund_id": str(refund.id),
        "order_code": order.order_code,
        "amount_inr": micro_inr_to_inr_str(refund.amount_micro_inr),
        "idempotent_replay": False,
    }


async def get_refund_status(
    session: AsyncSession, *, order_code: str, customer_id: str
) -> dict[str, Any]:
    order, err = await _load_owned_order(session, order_code, customer_id)
    if err or order is None:
        return err or {"error": "order_not_found"}
    refund = await session.scalar(select(MockRefund).where(MockRefund.order_id == order.id))
    if refund is None:
        return {"order_code": order.order_code, "status": "no_refund", "order_status": order.status}
    return {
        "order_code": order.order_code,
        "refund_id": str(refund.id),
        "status": refund.status,
        "amount_inr": micro_inr_to_inr_str(refund.amount_micro_inr),
        "reason": refund.reason,
        "created_at": refund.created_at.isoformat() if refund.created_at else None,
    }


async def execute_tool(
    session: AsyncSession,
    name: str,
    arguments: dict[str, Any],
    *,
    customer_id: str,
    explicit_confirmed: bool,
) -> dict[str, Any]:
    if name == "get_order_details":
        return await get_order_details(
            session, order_code=str(arguments.get("order_code", "")), customer_id=customer_id
        )
    if name == "check_refund_eligibility":
        return await check_refund_eligibility(
            session,
            order_code=str(arguments.get("order_code", "")),
            customer_id=customer_id,
            reason=str(arguments.get("reason", "")),
        )
    if name == "issue_refund":
        # CRITICAL: Never let the LLM bypass explicit user confirmation!
        # Both the caller's explicit_confirmed flag AND tool arg must be True.
        effective_confirmed = bool(explicit_confirmed and arguments.get("confirmed") is True)
        return await issue_refund(
            session,
            order_code=str(arguments.get("order_code", "")),
            customer_id=customer_id,
            reason=str(arguments.get("reason", "")),
            idempotency_key=str(arguments.get("idempotency_key", "")),
            confirmed=effective_confirmed,
            amount_inr=arguments.get("amount_inr"),
        )
    if name == "get_refund_status":
        return await get_refund_status(
            session, order_code=str(arguments.get("order_code", "")), customer_id=customer_id
        )
    return {"error": "unknown_tool", "message": f"Tool '{name}' is not registered."}
