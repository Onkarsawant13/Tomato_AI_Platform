# Tomato AI Platform — Live Verification Report

Date: `2026-12-25`
Branch: `code0/c-users-sawan-code0-plans-phase-2-intelligent-routing-resili`
Base commit prior to release fixes: `2dce22f`
GitHub Actions CI run (`2dce22f`): [`51780982813`](https://github.com/Onkarsawant13/Tomato_AI_Platform/actions/runs/51780982813) — **PASS** (`completed / success`, including Redis 7 integration container and dashboard production build).

> All results below are **real observed outputs** — no mocks were used for live provider/Docker verification, and no synthetic benchmark is presented as live traffic.

## 1. Docker Compose Stack & Migrations

| Check | Status | Evidence |
| --- | --- | --- |
| `docker compose config --quiet` | **PASS** | Exit code `0` |
| Full stack startup (`10` services) | **PASS** | `postgres`, `redis`, `gateway`, `control-plane`, `dashboard`, `nginx`, `mcp-server`, `refund-agent` all **healthy**; `trace-worker` and `eval-worker` running cleanly |
| Additive Alembic upgrades | **PASS** | Upgraded existing volume in place: `0003_route_policies -> 0004 -> 0005 -> 0006 -> 0007 -> 0008_phase7_refund_agent` |
| Local `all-MiniLM-L6-v2` embedder | **PASS** | `/readyz` returned `{"status":"ready","semantic_cache_embedder":"loaded"}`; container inference returned `dim=384`, paraphrase cosine `0.9764` (`local_files_only=True`) |
| Oracle ARM64 prod overlay syntax | **PASS** | `docker compose -f docker-compose.yml -f deploy/oracle/docker-compose.prod.yml config --quiet` exited `0` |
| Public HTTPS cloud deployment | **BLOCKED** | Not provisioned (no Oracle VM / domain selected; zero paid resources created) |

## 2. Live End-to-End Acceptance Suite (Real Gemini & Groq)

| # | Criterion | Status | Actual Evidence |
| --- | --- | --- | --- |
| 1 | OpenAI-compatible chat completion (`model: "auto"`) | **PASS** | HTTP 200 served by `groq` (`openai/gpt-oss-20b`), real usage returned (`78` in / `24` out) |
| 2 | Genuine SSE streaming & tool calls | **PASS** | `33` incremental SSE chunks (`first=224ms`, `last=269ms`, `[DONE]`) + live tool call HTTP 200 |
| 3 | Chaos fallback in both directions (`ENABLE_EVAL_HOOKS=true`) | **PASS** | `fail-provider=gemini -> groq`, `fail-provider=groq -> gemini`; both circuits stayed `CLOSED` |
| 4 | Rate-limit enforcement (`HTTP 429`) | **PASS** | `rpm=1`: 1st `HTTP 200`, 2nd `HTTP 429` with `Retry-After: 60` |
| 5 | Token & INR budget enforcement (`HTTP 429`) | **PASS** | `budget_inr=0` preserved (not defaulted) -> `HTTP 429 code=insufficient_quota` |
| 6 | PII redaction before provider & traces | **PASS** | `leaked=False`; trace recorded `{"pii_redacted": {"pan": 1, "email": 1, "phone": 1, "aadhaar": 1}}` with zero raw values |
| 7 | Blocked-topic policy | **PASS** | `HTTP 400 code=content_policy_violation` before provider call |
| 8 | Semantic cache paraphrase hit (`pgvector` + MiniLM) | **PASS** | Paraphrased query returned `X-Tomato-Cache: semantic` (`avg_semantic_latency_ms: 25.61 ms`, zero provider call) |
| 9 | Semantic cache cross-team isolation | **PASS** | Team B received cache miss (`X-Tomato-Cache: None`) for Team A's cached query |
| 10 | JSON schema validation | **PASS** | `response_format: json_schema` validated `{"status": "ok", "code": 200}` via `gemini` |
| 11 | Prompt promotion & rollback (zero redeploy) | **PASS** | Verified `e2e-tag@v2 -> rollback e2e-tag@v1` without restart (first live run) |
| 12 | Real v1 vs v2 eval across Gemini & Groq | **PASS** | `eval-worker` ran via gateway: `v1=0.0` vs `v2=1.0` on **both** `openai/gpt-oss-20b` (`376/474 ms`, `₹0.002785/₹0.003268` ref) and `gemini-3.5-flash-lite` (`1211/2527 ms`, `₹0.001218` ref) |
| 13 | Async trace persistence (Redis Streams → Postgres) | **PASS** | `trace-worker` drained `XLEN=15+` with `DLQ=0`, persisted redacted rows to `traces` |
| 14 | Refund agent end-to-end tool execution | **PASS** | Unconfirmed run stopped after `get_order_details` + `check_refund_eligibility`. Confirmed run executed all 4 tools (`get_order_details`, `check_refund_eligibility`, `issue_refund`, `get_refund_status`) → `processed`, `₹450.00`, `refund_id: 25f4da05-82a3-4cc6-8400-251e7271b3ba`, `5` gateway trace IDs |
| 15 | MCP read-only analytics server | **PASS** | `get_top_spending_teams` returned ranked PostgreSQL reference spend (`eval-690a8cc...` top spender at `₹0.058032`, `1548` tokens) |
| 16 | A/B routing & shadow safety | **PASS** | Unit-tested deterministic SHA-256 weighted bucketing (`1,000` samples) and shadow tool/stream stripping (`test_phase9_bonus.py`) |

## 3. Issues Discovered & Fixed During Live Acceptance

1. **`semantic_cache.py` pgvector comparator**: `JSON().with_variant(Vector(384), "postgresql")` did not expose `.cosine_distance()` on the base SQLAlchemy comparator. Fixed using `cast(SemanticCacheEntry.embedding, Vector(384)).cosine_distance(query_vec)` and verified live against PostgreSQL 16 + `pgvector`.
2. **`gemini.py` Gemini 3.5 `thoughtSignature` requirement**: Gemini 3.5 requires `thoughtSignature` echoed on assistant `functionCall` parts in multi-turn tool calling (and `skip_thought_signature_validator` when resuming tool history originated from another provider like Groq). Fixed in `packages/tomato_shared/providers/gemini.py` and verified live with the 5-turn LangGraph refund agent!
3. **`groq.py` cross-provider tool-call sanitization**: Stripped Gemini-specific `extra_content` / `thought_signature` keys from assistant `tool_calls` before sending to Groq.
4. **Dockerfiles**: Installed CPU PyTorch + `.[embeddings]` + baked `all-MiniLM-L6-v2` into `/hf_cache` in `services/gateway/Dockerfile` (so runtime uses `local_files_only=True` without silent degradation). Fixed worker Dockerfiles (`trace-worker`, `eval-worker`, `refund-agent`, `mcp-server`).

## 4. Measured Performance (Live vs Synthetic)

### A. Live Docker Stack (Real Gemini & Groq + PostgreSQL/pgvector + Redis + MiniLM)
Observed from `/api/admin/metrics/overview` over `38` real requests:
- **Average gateway overhead**: **`24.94 ms`** (single uncached turn down to `4.64 ms`)
- **Semantic cache hit latency**: **`25.61 ms`** (~19× faster than LLM p50)
- **Average TTFT**: `348.3 ms` (includes real upstream RTT)
- **p50 / p95 end-to-end latency**: `482.3 ms` / `2,486.5 ms`

### B. Synthetic 50-Concurrent-Stream Benchmark (`scripts/load_test_50_streams.py`)
> Controlled in-process synthetic provider (`20 ms` first chunk, `10 ms` inter-chunk) used solely to avoid exhausting free-tier API quotas. Never used in production.
- **50 concurrent streams**, `0` errors (`0.0%`), **`437.98 req/s`**
- **p50 / p95 gateway overhead**: **`6.27 ms` / `21.62 ms`** (target `< 50 ms` ✅)

## 5. Dashboard Browser Verification
Verified interactively at `http://localhost/dashboard/` (desktop `1280×800` and mobile `390×844`):
- **PASS**: Zero console errors, zero failed network requests, zero horizontal overflow on mobile.
- **PASS**: All 7 tabs (`Overview`, `Governance`, `Cache`, `Prompts`, `Traces`, `Playground`, `Agent`) render cleanly.
- **PASS**: Admin-protected tabs display in-memory key login prompt (no `localStorage`).

## 6. Automated Unit/Integration Tests
- `.\.venv311\Scripts\python.exe -m pytest -q`: **`71 passed, 4 skipped`** (2 credential-gated live smoke tests + 2 local Redis tests that run in GitHub Actions CI via `redis:7-alpine`).
- `npm --prefix frontend run build`: **PASS** (`tsc -b && vite build`, 29 modules).
