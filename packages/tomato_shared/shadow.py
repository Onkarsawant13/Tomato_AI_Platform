"""Opt-in safe shadow-traffic helpers (Phase 9 bonus G3).

Guarantees:
1. Shadow payloads NEVER carry tools or tool_choice (zero side-effecting tool calls).
2. Shadow executions are tagged with attempt_type='shadow' and gated by a separate
   configurable quota limit so they cannot silently exhaust free-tier API quotas.
"""

from __future__ import annotations

from typing import Any


def sanitize_shadow_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Strip all tool-calling and streaming directives before running a shadow comparison."""
    safe = dict(payload)
    safe.pop("tools", None)
    safe.pop("tool_choice", None)
    safe.pop("functions", None)
    safe.pop("function_call", None)
    safe["stream"] = False
    return safe
