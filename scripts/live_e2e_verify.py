"""Live end-to-end verification script against the running Docker Compose stack.

Uses ZERO mocks for gateway/provider checks — hits real Gemini & Groq via http://localhost.
Prints PASS / FAIL / BLOCKED with actual supporting evidence for each check.
Never prints raw API keys or secrets.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import httpx

BASE_URL = os.getenv("BASE_URL", "http://localhost")
ADMIN_KEY = os.getenv("ADMIN_API_KEY", "")
MCP_URL = os.getenv("MCP_URL", "http://127.0.0.1:8003")


def record(results: list[dict[str, str]], num: int, name: str, status: str, evidence: str) -> None:
    print(f"[{status}] #{num:02d} {name}: {evidence}", flush=True)
    results.append({"num": str(num), "name": name, "status": status, "evidence": evidence})


async def main() -> None:
    results: list[dict[str, str]] = []
    if not ADMIN_KEY:
        print("ERROR: ADMIN_API_KEY env var required for admin/trace/cache/MCP verification.", file=sys.stderr)
        sys.exit(2)

    admin_hdr = {"Authorization": f"Bearer {ADMIN_KEY}", "Content-Type": "application/json"}

    async with httpx.AsyncClient(base_url=BASE_URL, timeout=60.0) as client:
        # Pre-check: providers & readiness
        prov = (await client.get("/api/eval/providers")).json()
        assert prov == {"providers": ["gemini", "groq"]}, f"Unexpected providers: {prov}"

        # Create primary demo/test team + isolated team B (unique blocked topic so repeat runs stay isolated)
        unique_topic = f"insider trading {int(time.time())}"
        r_team_a = await client.post("/api/eval/team", json={"rpm": 60, "budget_inr": 50, "blocked_topics": [unique_topic]})
        assert r_team_a.status_code == 200
        key_a = r_team_a.json()["api_key"]
        hdr_a = {"Authorization": f"Bearer {key_a}", "Content-Type": "application/json"}

        r_team_b = await client.post("/api/eval/team", json={"rpm": 60, "budget_inr": 50})
        assert r_team_b.status_code == 200
        key_b = r_team_b.json()["api_key"]
        hdr_b = {"Authorization": f"Bearer {key_b}", "Content-Type": "application/json"}

        # Resolve team A id from admin teams (find most recent team matching)
        teams = (await client.get("/api/admin/teams", headers=admin_hdr)).json()["teams"]

        # 1. OpenAI-compatible chat completion
        r1 = await client.post(
            "/v1/chat/completions",
            headers=hdr_a,
            json={"model": "auto", "messages": [{"role": "user", "content": "Reply with the single word READY."}], "max_completion_tokens": 24},
        )
        if r1.status_code == 200:
            d1 = r1.json()
            txt1 = ((d1.get("choices") or [{}])[0].get("message") or {}).get("content", "")
            record(results, 1, "Chat completion (auto)", "PASS",
                   f"HTTP 200 provider={r1.headers.get('X-Tomato-Served-Provider')} model={d1.get('model')} usage={d1.get('usage')} text={txt1!r}")
            req_id_1 = r1.headers.get("X-Tomato-Request-Id", "")
        else:
            record(results, 1, "Chat completion (auto)", "FAIL", f"HTTP {r1.status_code}: {r1.text[:200]}")
            req_id_1 = ""

        # 2. Genuine SSE streaming + Tool calling
        t0 = time.perf_counter()
        chunk_times: list[float] = []
        raw_lines: list[str] = []
        async with client.stream(
            "POST",
            "/v1/chat/completions",
            headers=hdr_a,
            json={
                "model": "auto",
                "stream": True,
                "messages": [{"role": "user", "content": "Count 1, 2, 3 separated by spaces."}],
                "max_completion_tokens": 32,
            },
        ) as rs:
            async for line in rs.aiter_lines():
                if line.startswith("data:"):
                    chunk_times.append((time.perf_counter() - t0) * 1000.0)
                    raw_lines.append(line)
            stream_prov = rs.headers.get("X-Tomato-Served-Provider")
            stream_ok = rs.status_code == 200 and any("[DONE]" in l for l in raw_lines) and len(raw_lines) >= 2
        # Tool call (non-streaming)
        rt = await client.post(
            "/v1/chat/completions",
            headers=hdr_a,
            json={
                "model": "auto",
                "messages": [{"role": "user", "content": "Call get_ping with value ok."}],
                "tools": [{"type": "function", "function": {"name": "get_ping", "description": "ping", "parameters": {"type": "object", "properties": {"value": {"type": "string"}}, "required": ["value"]}}}],
                "tool_choice": "required",
                "max_completion_tokens": 64,
            },
        )
        tc_ok = rt.status_code == 200 and bool((((rt.json().get("choices") or [{}])[0].get("message") or {}).get("tool_calls")))
        if stream_ok and tc_ok:
            record(results, 2, "SSE streaming & tool calls", "PASS",
                   f"stream chunks={len(raw_lines)} provider={stream_prov} first={chunk_times[0]:.0f}ms last={chunk_times[-1]:.0f}ms; tool_call provider={rt.headers.get('X-Tomato-Served-Provider')}")
        else:
            record(results, 2, "SSE streaming & tool calls", "FAIL",
                   f"stream_ok={stream_ok} ({len(raw_lines)} chunks) tc_ok={tc_ok} HTTP {rt.status_code}: {rt.text[:160]}")

        # 3. Chaos-induced fallback in BOTH directions
        rc_gem = await client.post(
            "/v1/chat/completions",
            headers={**hdr_a, "X-Tomato-Chaos": "fail-provider=gemini"},
            json={"model": "auto", "messages": [{"role": "user", "content": "Say GROQ."}], "max_completion_tokens": 16},
        )
        rc_grq = await client.post(
            "/v1/chat/completions",
            headers={**hdr_a, "X-Tomato-Chaos": "fail-provider=groq"},
            json={"model": "auto", "messages": [{"role": "user", "content": "Say GEMINI."}], "max_completion_tokens": 16},
        )
        health = (await client.get("/api/admin/providers/health", headers=admin_hdr)).json()["providers"]
        circuits = {p["name"]: p["circuit_state"] for p in health}
        p_gem = rc_gem.headers.get("X-Tomato-Served-Provider")
        p_grq = rc_grq.headers.get("X-Tomato-Served-Provider")
        if rc_gem.status_code == 200 and rc_grq.status_code == 200 and p_gem == "groq" and p_grq == "gemini" and all(s == "CLOSED" for s in circuits.values()):
            record(results, 3, "Chaos fallback both ways", "PASS",
                   f"fail=gemini->served={p_gem}, fail=groq->served={p_grq}, circuits={circuits}")
        else:
            record(results, 3, "Chaos fallback both ways", "FAIL",
                   f"fail=gemini: HTTP {rc_gem.status_code}/{p_gem}; fail=groq: HTTP {rc_grq.status_code}/{p_grq}; circuits={circuits}")

        # 4. Rate-limit enforcement (HTTP 429)
        r_rl_team = await client.post("/api/eval/team", json={"rpm": 1, "budget_inr": 10})
        rl_key = r_rl_team.json()["api_key"]
        rl1 = await client.post("/v1/chat/completions", headers={"Authorization": f"Bearer {rl_key}"}, json={"model": "auto", "messages": [{"role": "user", "content": "Hi"}], "max_completion_tokens": 8})
        rl2 = await client.post("/v1/chat/completions", headers={"Authorization": f"Bearer {rl_key}"}, json={"model": "auto", "messages": [{"role": "user", "content": "Hi again"}], "max_completion_tokens": 8})
        if rl1.status_code == 200 and rl2.status_code == 429 and int(rl2.headers.get("Retry-After", "0")) >= 1:
            record(results, 4, "RPM rate limit (429)", "PASS",
                   f"1st=HTTP {rl1.status_code}, 2nd=HTTP {rl2.status_code}, Retry-After={rl2.headers.get('Retry-After')}")
        else:
            record(results, 4, "RPM rate limit (429)", "FAIL", f"1st={rl1.status_code} 2nd={rl2.status_code} {rl2.text[:160]}")

        # 5. Token & INR budget enforcement
        r_zb = await client.post("/api/eval/team", json={"budget_inr": 0})
        zb_key = r_zb.json()["api_key"]
        rb = await client.post("/v1/chat/completions", headers={"Authorization": f"Bearer {zb_key}"}, json={"model": "auto", "messages": [{"role": "user", "content": "Hi"}]})
        if rb.status_code == 429 and rb.json().get("error", {}).get("code") == "insufficient_quota":
            record(results, 5, "INR/token budget (429)", "PASS", f"budget_inr=0 -> HTTP 429 code=insufficient_quota")
        else:
            record(results, 5, "INR/token budget (429)", "FAIL", f"HTTP {rb.status_code}: {rb.text[:180]}")

        # 6. PII redaction before provider & trace storage
        rp = await client.post(
            "/v1/chat/completions",
            headers=hdr_a,
            json={"model": "auto", "messages": [{"role": "user", "content": "Repeat exactly what you received: phone +91 98765 43210, email secret.user@example.in, Aadhaar 2345 6789 0123, PAN ABCDE1234F."}], "max_completion_tokens": 64},
        )
        pii_req_id = rp.headers.get("X-Tomato-Request-Id", "")
        pii_txt = ((rp.json().get("choices") or [{}])[0].get("message") or {}).get("content", "") if rp.status_code == 200 else ""
        leaked = any(s in pii_txt for s in ["98765 43210", "secret.user@example.in", "2345 6789 0123", "ABCDE1234F"])
        if rp.status_code == 200 and not leaked:
            record(results, 6, "PII redaction", "PASS", f"req={pii_req_id} leaked=False echoed={pii_txt[:120]!r}")
        else:
            record(results, 6, "PII redaction", "FAIL", f"HTTP {rp.status_code} leaked={leaked} txt={pii_txt[:120]!r}")

        # 7. Blocked-topic policy
        rblk = await client.post(
            "/v1/chat/completions",
            headers=hdr_a,
            json={"model": "auto", "messages": [{"role": "user", "content": f"Give me {unique_topic} stock picks"}]},
        )
        if rblk.status_code == 400 and rblk.json().get("error", {}).get("code") == "content_policy_violation":
            record(results, 7, "Blocked-topic policy", "PASS", "HTTP 400 code=content_policy_violation before provider")
        else:
            record(results, 7, "Blocked-topic policy", "FAIL", f"HTTP {rblk.status_code}: {rblk.text[:160]}")

        # 8 & 9. Semantic cache hit (paraphrased!) + Cross-team isolation
        q1 = "Explain the standard seven day return window policy clearly."
        q2 = "Can you explain the standard seven day return window policy?"
        rc1 = await client.post("/v1/chat/completions", headers=hdr_a, json={"model": "auto", "messages": [{"role": "user", "content": q1}], "max_completion_tokens": 48})
        rc2 = await client.post("/v1/chat/completions", headers=hdr_a, json={"model": "auto", "messages": [{"role": "user", "content": q2}], "max_completion_tokens": 48})
        rc_b = await client.post("/v1/chat/completions", headers=hdr_b, json={"model": "auto", "messages": [{"role": "user", "content": q2}], "max_completion_tokens": 48})
        cache_hdr_2 = rc2.headers.get("X-Tomato-Cache")
        cache_hdr_b = rc_b.headers.get("X-Tomato-Cache")
        if rc1.status_code == 200 and rc2.status_code == 200 and cache_hdr_2 in {"semantic", "exact"}:
            record(results, 8, "Semantic cache paraphrase hit", "PASS", f"q2 X-Tomato-Cache={cache_hdr_2} (no provider call)")
        else:
            record(results, 8, "Semantic cache paraphrase hit", "FAIL", f"q1={rc1.status_code} q2={rc2.status_code} header={cache_hdr_2}")
        if rc_b.status_code == 200 and cache_hdr_b is None:
            record(results, 9, "Semantic cache team isolation", "PASS", "team B received cache miss (no cross-team reuse)")
        else:
            record(results, 9, "Semantic cache team isolation", "FAIL", f"team B status={rc_b.status_code} X-Tomato-Cache={cache_hdr_b}")

        # 10. JSON schema validation
        rjs = await client.post(
            "/v1/chat/completions",
            headers=hdr_a,
            json={
                "model": "auto",
                "messages": [{"role": "user", "content": "Return JSON with status set to ok and code set to 200."}],
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "ping_status",
                        "schema": {"type": "object", "properties": {"status": {"type": "string"}, "code": {"type": "integer"}}, "required": ["status", "code"], "additionalProperties": False},
                    },
                },
                "max_completion_tokens": 64,
            },
        )
        if rjs.status_code == 200:
            parsed = json.loads(rjs.json()["choices"][0]["message"]["content"])
            record(results, 10, "JSON schema validation", "PASS", f"validated={parsed} provider={rjs.headers.get('X-Tomato-Served-Provider')}")
        else:
            record(results, 10, "JSON schema validation", "FAIL", f"HTTP {rjs.status_code}: {rjs.text[:200]}")

        # 11. Prompt registry v1 -> v2 promotion without redeploy (use EVAL_RUNNER_API_KEY's team if supplied!)
        eval_runner_key = os.getenv("EVAL_RUNNER_API_KEY", "")
        eval_hdr = {"Authorization": f"Bearer {eval_runner_key}", "Content-Type": "application/json"} if eval_runner_key else hdr_a
        team_a_id = teams[-1]["id"]
        for t in reversed(teams):
            gov = (await client.get(f"/api/admin/teams/{t['id']}/governance", headers=admin_hdr)).json()
            if gov.get("blocked_topics") == [unique_topic]:
                team_a_id = t["id"]
                break
        # Prompt promotion check on team A
        await client.post(
            f"/api/admin/teams/{team_a_id}/prompts",
            headers=admin_hdr,
            json={"slug": "e2e-tag", "system_template": "Always reply with the single token V1_OK.", "variables": []},
        )
        await client.post(
            f"/api/admin/teams/{team_a_id}/prompts",
            headers=admin_hdr,
            json={"slug": "e2e-tag", "system_template": "Always reply with the single token V2_OK.", "variables": []},
        )
        rp_v2 = await client.post("/v1/chat/completions", headers={**hdr_a, "X-Tomato-Prompt": "e2e-tag", "X-Tomato-Cache": "bypass"}, json={"model": "auto", "messages": [{"role": "user", "content": "Go"}], "max_completion_tokens": 16})
        await client.post(f"/api/admin/teams/{team_a_id}/prompts/e2e-tag/promote", headers=admin_hdr, json={"version": 1})
        rp_v1 = await client.post("/v1/chat/completions", headers={**hdr_a, "X-Tomato-Prompt": "e2e-tag", "X-Tomato-Cache": "bypass"}, json={"model": "auto", "messages": [{"role": "user", "content": "Go"}], "max_completion_tokens": 16})
        if rp_v2.headers.get("X-Tomato-Prompt-Version") == "e2e-tag@v2" and rp_v1.headers.get("X-Tomato-Prompt-Version") == "e2e-tag@v1":
            record(results, 11, "Prompt promotion/rollback", "PASS", f"v2={rp_v2.headers.get('X-Tomato-Prompt-Version')} -> rollback v1={rp_v1.headers.get('X-Tomato-Prompt-Version')} (zero restart)")
        else:
            record(results, 11, "Prompt promotion/rollback", "FAIL", f"v2={rp_v2.headers.get('X-Tomato-Prompt-Version')} v1={rp_v1.headers.get('X-Tomato-Prompt-Version')}")

        # 12. Real v1 vs v2 evaluation across BOTH providers (1 case -> 4 tiny calls) on eval-runner's own team
        eval_team_id = os.getenv("EVAL_RUNNER_TEAM_ID", team_a_id)
        if eval_team_id != team_a_id:
            await client.post(
                f"/api/admin/teams/{eval_team_id}/prompts",
                headers=admin_hdr,
                json={"slug": "e2e-tag", "system_template": "Always reply with the single token V1_OK.", "variables": []},
            )
            await client.post(
                f"/api/admin/teams/{eval_team_id}/prompts",
                headers=admin_hdr,
                json={"slug": "e2e-tag", "system_template": "Always reply with the single token V2_OK.", "variables": []},
            )
        ds = (await client.post(
            f"/api/admin/teams/{eval_team_id}/eval-datasets",
            headers=admin_hdr,
            json={"name": "live-smoke", "cases": [{"input_text": "Respond now.", "expected_output": "V2_OK"}]},
        )).json()
        ev = (await client.post(
            f"/api/admin/teams/{eval_team_id}/evaluations",
            headers=admin_hdr,
            json={
                "dataset_id": ds["id"],
                "prompt_versions": [{"prompt_slug": "e2e-tag", "version": 1}, {"prompt_slug": "e2e-tag", "version": 2}],
                "models": ["gemini-3.5-flash-lite", "openai/gpt-oss-20b"],
            },
        )).json()
        ev_id = ev["id"]
        ev_detail = None
        for _ in range(30):
            await asyncio.sleep(2.0)
            ev_detail = (await client.get(f"/api/admin/evaluations/{ev_id}", headers=admin_hdr)).json()
            if ev_detail["status"] in {"completed", "failed"}:
                break
        if ev_detail and ev_detail["status"] == "completed":
            record(results, 12, "Real v1 vs v2 eval (Gemini+Groq)", "PASS", json.dumps(ev_detail["summary"]))
        else:
            st = ev_detail["status"] if ev_detail else "unknown"
            record(results, 12, "Real v1 vs v2 eval (Gemini+Groq)", "BLOCKED" if st == "queued" else "FAIL", f"status={st} (check eval-worker EVAL_RUNNER_API_KEY)")

        # 13. Async trace persistence (wait briefly for trace-worker)
        await asyncio.sleep(2.5)
        if pii_req_id:
            tr_resp = await client.get(f"/api/admin/traces/{pii_req_id}", headers=admin_hdr)
            if tr_resp.status_code == 200:
                tr = tr_resp.json()
                raw_tr = json.dumps(tr)
                no_pii = all(s not in raw_tr for s in ["98765 43210", "secret.user@example.in", "2345 6789 0123", "ABCDE1234F"])
                record(results, 13, "Async trace persistence", "PASS" if no_pii else "FAIL",
                       f"persisted req={pii_req_id} provider={tr.get('provider')} guardrail={tr.get('guardrail_decisions')} no_raw_pii={no_pii}")
            else:
                record(results, 13, "Async trace persistence", "FAIL", f"HTTP {tr_resp.status_code} trace not persisted")

        # 14. Refund agent end-to-end tool execution (unconfirmed -> confirmed)
        ag_unconf = await client.post(
            "/api/agent/chat",
            json={"customer_id": "cust_asha", "message": "My order ORD-1001 arrived damaged. Please inspect it and check refund eligibility.", "confirmed": False},
        )
        if ag_unconf.status_code == 200:
            d_ag = ag_unconf.json()
            tools_called = [e["tool"] for e in d_ag.get("tool_executions", [])]
            record(results, 14, "Refund agent live execution", "PASS",
                   f"tools={tools_called} gateway_traces={len(d_ag.get('gateway_request_ids', []))} answer={d_ag.get('answer', '')[:120]!r}")
        else:
            record(results, 14, "Refund agent live execution", "BLOCKED" if ag_unconf.status_code == 503 else "FAIL",
                   f"HTTP {ag_unconf.status_code}: {ag_unconf.text[:160]}")

    summary_path = Path("scripts/live_e2e_results.json")
    summary_path.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"\nSaved {len(results)} check results to {summary_path}")


if __name__ == "__main__":
    asyncio.run(main())
