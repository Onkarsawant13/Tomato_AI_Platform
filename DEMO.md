# Tomato AI Platform — Hackathon Demo Walkthrough

Estimated runtime: **5 minutes**. Start the stack first with `docker compose up --build -d` and ensure `.env` contains `ADMIN_API_KEY`, `GEMINI_API_KEY`, and `GROQ_API_KEY`.

## 1. Evaluator Contract & Onboarding (30 s)
```bash
# List enabled free-tier providers
curl -s http://localhost/api/eval/providers
# -> {"providers":["gemini","groq"]}

# Create an evaluator team with RPM + INR budget + blocked topic
KEY=$(curl -s -X POST http://localhost/api/eval/team \
  -H "Content-Type: application/json" \
  -d '{"rpm": 10, "budget_inr": 50, "blocked_topics": ["insider trading"]}' \
  | python -c "import sys,json; print(json.load(sys.stdin)['api_key'])")
```

## 2. Routing, Streaming & Chaos Fallback (60 s)
```bash
# Ordinary completion with unknown model "auto" (routes via team policy)
curl -s -X POST http://localhost/v1/chat/completions \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"model":"auto","messages":[{"role":"user","content":"Reply with OK."}]}'

# Genuine incremental SSE streaming
curl -N -X POST http://localhost/v1/chat/completions \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"model":"auto","stream":true,"messages":[{"role":"user","content":"Count 1 to 5."}]}'

# Chaos fallback (requires ENABLE_EVAL_HOOKS=true): skips Gemini without tripping breaker
curl -i -X POST http://localhost/v1/chat/completions \
  -H "Authorization: Bearer $KEY" -H "X-Tomato-Chaos: fail-provider=gemini" \
  -H "Content-Type: application/json" \
  -d '{"model":"auto","messages":[{"role":"user","content":"Fallback test"}]}'
```

## 3. Guardrails & PII Redaction (45 s)
- **Blocked topic** (rejected with HTTP 400 *before* provider call):
  ```bash
  curl -i -X POST http://localhost/v1/chat/completions \
    -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
    -d '{"model":"auto","messages":[{"role":"user","content":"Give me insider trading tips"}]}'
  ```
- **PII redaction** (phone/email/Aadhaar/PAN redacted before provider & trace storage):
  Send `"Call +91 98765 43210, email a@b.com, Aadhaar 2345 6789 0123, PAN ABCDE1234F"` and open the **Traces** tab to verify only redaction counts (`pii_redacted`) were stored — zero raw values!

## 4. Semantic Cache (45 s)
Send two paraphrased eligible questions:
1. `"Explain the standard return window policy clearly"` → cache miss (hits provider)
2. `"Please explain the standard return window policy"` → **`X-Tomato-Cache: semantic`** (zero provider call!)
Open the **Cache** tab to show live exact/semantic hits, latency, and reference INR saved.

## 5. Dashboard Tour (60 s)
Open `http://localhost/dashboard/` and enter `ADMIN_API_KEY`:
- **Overview**: Request count, p50/p95 latency, error rate, cache hit rate, fallback rate, trace backlog/DLQ, live Redis provider health, team reference spend.
- **Governance**: Edit route strategies (`cheapest`/`fastest`/`best_quality`), RPM/INR/token budgets, blocked topics; inspect Usage Ledger & Policy Violations.
- **Prompts**: Create immutable v1/v2 versions, click **Promote v1** / **Promote v2** with zero restart; view Eval Comparison Reports.
- **Traces**: Click any trace row to inspect attempts, TTFT, gateway overhead, tokens, prompt version, and guardrail decisions.
- **Playground**: Interactive test console supporting route and chaos headers.
- **Agent**: Run the LangGraph Refund Agent for `cust_asha` / `ORD-1001` (first unchecked → returns `confirmation_required`; then check confirmation → creates mock refund and returns status + gateway trace IDs!).

## 6. MCP Analytics Query (30 s)
Query *"Which team spent the most yesterday?"* against `mcp-server`:
```bash
docker compose exec mcp-server python -c "
import urllib.request, json, os
req = urllib.request.Request(
  'http://127.0.0.1:8003/tools/get_top_spending_teams',
  data=json.dumps({'arguments': {'days': 1, 'limit': 5}}).encode(),
  headers={'Content-Type': 'application/json', 'Authorization': 'Bearer ' + os.environ['ADMIN_API_KEY']}
)
print(urllib.request.urlopen(req).read().decode())
"
```
