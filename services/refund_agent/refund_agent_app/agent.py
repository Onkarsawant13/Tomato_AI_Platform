"""LangGraph refund-resolution agent that calls LLMs EXCLUSIVELY through the Tomato gateway."""

from __future__ import annotations

import json
from typing import Any, TypedDict

import httpx
from langgraph.graph import END, StateGraph
from sqlalchemy.ext.asyncio import AsyncSession

from refund_agent_app.tools import TOOL_DEFINITIONS, execute_tool

MAX_ITERATIONS = 6
DEFAULT_SYSTEM_PROMPT = (
    "You are Tomato's refund-resolution assistant. "
    "Always inspect the order with get_order_details, verify eligibility with check_refund_eligibility, "
    "ask the customer for explicit confirmation before calling issue_refund, "
    "and confirm completion with get_refund_status. Never invent order or refund details."
)


class AgentState(TypedDict):
    messages: list[dict[str, Any]]
    customer_id: str
    explicit_confirmed: bool
    iterations: int
    tool_events: list[dict[str, Any]]
    gateway_request_ids: list[str]
    final_answer: str
    pending_tool_calls: list[dict[str, Any]]


async def run_refund_agent(
    *,
    session: AsyncSession,
    http_client: httpx.AsyncClient,
    gateway_base_url: str,
    gateway_api_key: str,
    customer_id: str,
    user_message: str,
    conversation_history: list[dict[str, Any]] | None = None,
    explicit_confirmed: bool = False,
    model: str = "auto",
    prompt_slug: str | None = None,
    max_iterations: int = MAX_ITERATIONS,
) -> dict[str, Any]:
    """Run the bounded LangGraph workflow exclusively against Tomato's OpenAI-compatible gateway."""
    url = f"{gateway_base_url.rstrip('/')}/v1/chat/completions"

    async def llm_node(state: AgentState) -> dict[str, Any]:
        headers: dict[str, str] = {
            "Authorization": f"Bearer {gateway_api_key}",
            "Content-Type": "application/json",
        }
        if prompt_slug:
            headers["X-Tomato-Prompt"] = prompt_slug
        payload: dict[str, Any] = {
            "model": model,
            "messages": state["messages"],
            "tools": TOOL_DEFINITIONS,
            "tool_choice": "auto",
            "stream": False,
        }
        resp = await http_client.post(url, headers=headers, json=payload, timeout=60.0)
        req_id = resp.headers.get("X-Tomato-Request-Id", "")
        new_req_ids = list(state["gateway_request_ids"])
        if req_id:
            new_req_ids.append(req_id)

        if resp.status_code >= 400:
            return {
                "gateway_request_ids": new_req_ids,
                "pending_tool_calls": [],
                "iterations": state["iterations"] + 1,
                "final_answer": f"Gateway returned HTTP {resp.status_code}: {resp.text[:240]}",
            }
        data = resp.json()
        msg = (data.get("choices") or [{}])[0].get("message") or {}
        tool_calls = msg.get("tool_calls") or []
        messages = list(state["messages"])
        messages.append(msg)
        return {
            "messages": messages,
            "gateway_request_ids": new_req_ids,
            "pending_tool_calls": tool_calls,
            "iterations": state["iterations"] + 1,
            "final_answer": msg.get("content") or "",
        }

    async def tool_node(state: AgentState) -> dict[str, Any]:
        messages = list(state["messages"])
        events = list(state["tool_events"])
        for call in state["pending_tool_calls"]:
            fn = call.get("function") or {}
            name = str(fn.get("name") or "")
            raw_args = fn.get("arguments") or "{}"
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            except json.JSONDecodeError:
                args = {}
            result = await execute_tool(
                session,
                name,
                args,
                customer_id=state["customer_id"],
                explicit_confirmed=state["explicit_confirmed"],
            )
            events.append({"tool": name, "arguments": args, "result": result})
            messages.append({
                "role": "tool",
                "tool_call_id": call.get("id", f"call_{name}"),
                "name": name,
                "content": json.dumps(result, separators=(",", ":")),
            })
        return {
            "messages": messages,
            "tool_events": events,
            "pending_tool_calls": [],
        }

    def should_continue(state: AgentState) -> str:
        if state["pending_tool_calls"] and state["iterations"] < max_iterations:
            return "tools"
        return END

    graph = StateGraph(AgentState)
    graph.add_node("llm", llm_node)
    graph.add_node("tools", tool_node)
    graph.set_entry_point("llm")
    graph.add_conditional_edges("llm", should_continue, {"tools": "tools", END: END})
    graph.add_edge("tools", "llm")
    compiled = graph.compile()

    initial_messages: list[dict[str, Any]] = []
    if not prompt_slug:
        initial_messages.append({"role": "system", "content": DEFAULT_SYSTEM_PROMPT})
    if conversation_history:
        initial_messages.extend(conversation_history)
    initial_messages.append({"role": "user", "content": user_message})

    final_state = await compiled.ainvoke({
        "messages": initial_messages,
        "customer_id": customer_id,
        "explicit_confirmed": explicit_confirmed,
        "iterations": 0,
        "tool_events": [],
        "gateway_request_ids": [],
        "final_answer": "",
        "pending_tool_calls": [],
    })
    return {
        "answer": final_state["final_answer"] or "Action processed.",
        "tool_executions": final_state["tool_events"],
        "gateway_request_ids": final_state["gateway_request_ids"],
        "iterations": final_state["iterations"],
    }
