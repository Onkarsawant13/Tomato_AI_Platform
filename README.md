# Tomato AI Platform

Independent, production-style OpenAI-compatible internal LLM gateway, control plane, async observability pipeline, prompt/evaluation platform, and LangGraph refund-resolution reference agent built for the **AccioJob AI Engineer Hackathon**.

## Live Deployment

- **Public Gateway & Evaluator URL:** https://13-233-126-24.sslip.io
- **Admin Dashboard:** https://13-233-126-24.sslip.io/dashboard/
- **GitHub Repository:** https://github.com/Onkarsawant13/Tomato_AI_Platform
- **Host:** AWS EC2 `c7i-flex.large` (`ap-south-1` Mumbai, Ubuntu 24.04 LTS, 64 GB encrypted `gp3`, Caddy HTTPS TLS)
- **Evaluator Contract:** `POST /v1/chat/completions`, `POST /api/eval/team`, `GET /api/eval/providers`

## Architecture

```text
Clients / Dashboard / Automated Evaluator
                  |
        Nginx (single public ingress)
     /            |               \
Gateway API   Control Plane   Refund Agent (LangGraph)
 (:8000)        (:8001)          (:8002)
   |  |  \          |               |
   |  |   +---------+--- calls ONLY Gateway (/v1/chat/completions)
   |  |             |
   |  +-- Redis Streams --> Trace Worker --> PostgreSQL (traces)
   |                        Eval Worker  --> Gateway --> Providers
   |
   +--> Gemini (gemini-3.5-flash-lite) & Groq (openai/gpt-oss-20b)
   +--> Redis (RPM, budget reservations, circuit breakers, Streams)
   +--> PostgreSQL + pgvector (teams, keys, ledger, prompts, evals, cache, orders)
   +--> MCP Analytics Server (bonus, read-only, authenticated)
```

### Independent Services

| Service | Responsibility |
| --- | --- |
| `gateway` (`services/gateway`) | OpenAI-compatible data plane (`POST /v1/chat/completions`), auth, RPM, Decimal budgets, PII/topic guardrails, JSON-schema validation/repair, pgvector semantic cache, routing, circuit breakers, non-blocking trace enqueue, `/metrics`. |
| `control-plane` (`services/control_plane`) | Evaluator contract (`/api/eval/*`) and authenticated admin APIs (`/api/admin/*`) for routing policies, governance, ledger, violations, cache analytics, prompts, evaluations, traces, and metrics. |
| `trace-worker` (`services/trace_worker`) | Redis Streams consumer-group worker persisting redacted traces idempotently to PostgreSQL with ACK-after-persist and dead-letter queue (`tomato:traces:dlq`). |
| `eval-worker` (`services/eval_worker`) | Background evaluation runner comparing prompt versions across real models strictly through the Tomato gateway (`X-Tomato-Cache: bypass`) with fallback attribution-mismatch guards. |
| `refund-agent` (`services/refund_agent`) | LangGraph reference agent with seeded mock orders. Holds **zero** direct Gemini/Groq credentials; calls LLMs exclusively via the Tomato gateway. |
| `mcp-server` (`services/mcp_server`) | Optional bonus read-only authenticated MCP analytics server. |
| `dashboard` (`frontend`) | React + TypeScript + Vite console with Overview, Governance, Cache, Prompts & Evals, Traces + Detail, API Playground, and Refund Agent tabs (zero hardcoded metrics). |
| `nginx` (`infra/nginx`) | Single public ingress routing `/v1/`, `/api/agent/`, `/dashboard/`, and `/`. |

## Free-Tier Provider Defaults & Reference Pricing

Enabled providers:
- **gemini**: `gemini-3.5-flash-lite` (`https://generativelanguage.googleapis.com/v1beta`)
- **groq**: `openai/gpt-oss-20b` (`https://api.groq.com/openai/v1`)
- OpenAI adapter remains optional and **disabled/unregistered**.

Published standard rates are maintained **only as reference costs** for routing, evaluations, and INR budget enforcement (never reported as actual free-tier bills):

| Model | Reference input / 1M tokens | Reference output / 1M tokens | Source checked 2026-12-25 |
| --- | ---: | ---: | --- |
| Gemini `gemini-3.5-flash-lite` | \$0.30 USD | \$2.50 USD | [Google model pricing](https://aistudio.google.com/docs/models/gemini-3.5-flash-lite) |
| Groq `openai/gpt-oss-20b` | \$0.17 USD | \$0.36 USD | [Groq model pricing](https://console.groq.com/docs/model/openai/gpt-oss-20b) |

Currency conversion uses configurable `USD_TO_INR_RATE` (default `84.0`) with integer **micro-INR** (`1 INR = 1,000,000 micro-INR`) and Python `Decimal` arithmetic — never floats. Missing/interrupted usage is stored as `NULL` tokens with `cost_basis="unknown"` and held conservatively against budget reservations so repeated interrupted streams cannot bypass budgets.

## Exact Automated Evaluator Contract

All evaluator endpoints share the same base URL as the gateway:

1. `POST /api/eval/team`
   - Accepts empty/omitted body or optional `{"rpm": 60, "budget_inr": 100, "blocked_topics": []}` (zero values `0` are preserved!).
   - Creates exactly one team and one hashed API key (`SHA-256` HMAC).
   - Response: `{"api_key": "tm_live_..."}`.
2. `GET /api/eval/providers`
   - Response: `{"providers": ["gemini", "groq"]}`.
3. `POST /v1/chat/completions`
   - Auth: `Authorization: Bearer <team_api_key>`.
   - Supports non-streaming, genuine incremental SSE (`stream: true`), tools & tool-call deltas, unknown models such as `"auto"`, `X-Tomato-Route: <route_name>`, `X-Tomato-Prompt: <slug>`, `X-Tomato-Prompt-Version: <n>`, `X-Tomato-Cache: bypass`, and OpenAI-compatible `response_format` JSON schema validation (+ at most 1 repair round).
4. Chaos hook (only when `ENABLE_EVAL_HOOKS=true`, default `false`):
   - `X-Tomato-Chaos: fail-provider=gemini` or `X-Tomato-Chaos: fail-provider=groq`
   - Skips the named provider consistently, bypasses cache read & write, falls back to the healthy provider, and leaves global circuit-breaker state untouched.

### Example Commands

```bash
# 1. Create an evaluator team
curl -s -X POST http://localhost/api/eval/team \
  -H "Content-Type: application/json" \
  -d '{"rpm": 60, "budget_inr": 100, "blocked_topics": []}'

# 2. List enabled providers
curl -s http://localhost/api/eval/providers

# 3. OpenAI-compatible chat completion
curl -s -X POST http://localhost/v1/chat/completions \
  -H "Authorization: Bearer $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"auto","messages":[{"role":"user","content":"Hello!"}]}'

# 4. Chaos fallback test (when ENABLE_EVAL_HOOKS=true)
curl -i -X POST http://localhost/v1/chat/completions \
  -H "Authorization: Bearer $API_KEY" \
  -H "X-Tomato-Chaos: fail-provider=gemini" \
  -H "Content-Type: application/json" \
  -d '{"model":"auto","messages":[{"role":"user","content":"Fallback test"}]}'
```

## Schema-Constrained Streaming Tradeoff

Ordinary streaming (`stream: true` without `response_format`) is **genuinely incremental SSE** — chunks flush immediately after first-chunk prefetch (for pre-first-event fallback). When `response_format` (`json_object` or `json_schema`) is supplied with `stream: true`, the gateway **buffers** the response, validates it against the local-only JSON Schema (performing at most one accounted repair round), and emits only the validated JSON payload before `[DONE]`. Remote `$ref` URLs are strictly forbidden and schema size/depth/node count are bounded.

## Semantic Cache False-Hit Precautions

Uses local Sentence Transformers `all-MiniLM-L6-v2` (`local_files_only=True`, no paid embedding API) and PostgreSQL `pgvector` `Vector(384)`. Cosine similarity alone does **not** guarantee identical intent; therefore the cache enforces:
1. Strict `team_id` isolation and exact `context_hash` matching (system messages, prompt version, route, strategy, requested model, generation params, guardrail policy version).
2. Exact-match lookup before embedding similarity inference (non-blocking via `asyncio.to_thread`).
3. Conservative exclusions for tools, structured output, streaming, chaos requests, multi-turn history, short/ambiguous inputs, dynamic/personalized keywords, and identifier-heavy queries.
4. Exact polarity/negation token signature and numeric token signature equality before returning a semantic hit.

## Setup, Migrations & Local Startup

```powershell
# 1. Configure environment (never commit .env!)
Copy-Item .env.example .env
# Set a unique POSTGRES_PASSWORD, ADMIN_API_KEY, and free-tier GEMINI_API_KEY / GROQ_API_KEY

# 2. Validate Compose config and start stack
docker compose config --quiet
docker compose up --build -d
docker compose ps
```

Database migrations are linear (`0001_initial` → `0008_phase7_refund_agent`):
- `0001_initial` — teams, api_keys, providers, routing_policies
- `0002_free_tier_providers` — Gemini/Groq reference pricing
- `0003_route_policies` — per-route strategies & quality scores
- `0004_phase3_budgets_guardrails` — usage_reservations, usage_ledger, policy_violations, Decimal budgets
- `0005_phase4_semantic_cache` — pgvector `semantic_cache` & `cache_metric_events`
- `0006_phase5_prompts_evals` — prompts, prompt_versions, eval_datasets, eval_cases, evaluations, evaluation_results
- `0007_phase6_traces` — `traces` table for async Redis Streams pipeline
- `0008_phase7_refund_agent` — `mock_orders` (seeded) & `mock_refunds`

## Environment Variables (No Secrets)

See [`.env.example`](.env.example) for the complete list: `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `REDIS_URL`, `GEMINI_API_KEY`, `GEMINI_BASE_URL`, `GEMINI_MODEL`, `GROQ_API_KEY`, `GROQ_BASE_URL`, `GROQ_MODEL`, `EMBEDDINGS_MODEL_PATH`, `CACHE_ENABLED`, `CACHE_SIMILARITY_THRESHOLD`, `CACHE_TTL_SECONDS`, `USD_TO_INR_RATE`, `BUDGET_PERIOD`, `DEFAULT_MAX_OUTPUT_TOKENS`, `MAX_OUTPUT_TOKENS_CAP`, `ENABLE_EVAL_HOOKS`, `ADMIN_API_KEY`, `API_KEY_PEPPER`, `EVAL_RUNNER_API_KEY`, `TOMATO_AGENT_API_KEY`, `PROVIDER_MAX_RETRIES`, `PROVIDER_TIMEOUT_SECONDS`, `REQUEST_DEADLINE_SECONDS`, `CIRCUIT_BREAKER_*`.

## Actual Verification & Benchmark Results

All numbers below were measured directly in this workspace — nothing is fabricated.

### Automated Tests & Builds

| Check | Result |
| --- | --- |
| `.\.venv311\Scripts\python.exe -m pytest -q` (final after production fixes) | **75 passed, 4 skipped** (2 live-provider smoke tests + 2 local Redis integration tests) |
| CI deadline reliability loop (10 runs) | **10/10 passed** |
| `npm --prefix frontend run build` | Passed (`tsc -b && vite build`, 29 modules, ~1.29 s) |
| `docker compose config --quiet` | Exit code 0 (valid Compose config) |
| Alembic migration chain | Single linear head `0008_phase7_refund_agent` |

### 50-Concurrent-Stream Load Test (`scripts/load_test_50_streams.py`)

> **Condition disclosure:** Measured using an in-process **synthetic controlled streaming provider** fixture (`20 ms` first chunk, `10 ms` inter-chunk) to respect free-tier API quotas. Synthetic providers are never used in the production runtime. For live Compose testing, use `infra/k6/stream_50.js`.

| Metric | Measured Value |
| --- | ---: |
| Concurrency | 50 streams |
| Errors / Error rate | 0 (0.0%) |
| Throughput | 437.98 req/s |
| p50 / p95 end-to-end latency | 36.27 ms / 51.62 ms |
| p50 / p95 TTFT | 36.26 ms / 51.57 ms |
| **p50 / p95 gateway overhead** | **6.27 ms / 21.62 ms** (target: < 50 ms ✅) |

### Live Provider Verification Status

- **Gemini (`gemini-3.5-flash-lite`)**: Verified live during Phase 1 (completion, usage, streamed tool calls). Re-run anytime with `RUN_PROVIDER_SMOKE_TESTS=true` and `GEMINI_API_KEY`.
- **Groq (`openai/gpt-oss-20b`)**: Adapter and compatibility unit tests pass; live smoke test awaits `GROQ_API_KEY` in the runtime environment.

## Security Design

- API keys are generated with `secrets.token_urlsafe(32)`, stored only as HMAC-SHA256 digests (`API_KEY_PEPPER`), compared with `hmac.compare_digest`, and returned once.
- PostgreSQL, Redis, and local Nginx ports bind to `127.0.0.1` only in Docker Compose.
- Dashboard holds `ADMIN_API_KEY` strictly in memory and refuses to send it over plain HTTP to non-loopback hosts.
- Remote deployments must terminate TLS at a trusted HTTPS reverse proxy before exposing Nginx, keep `ENABLE_EVAL_HOOKS=false` unless explicitly running evaluations, and configure global safety quotas when evaluator hooks are enabled.
- PII (`[PHONE]`, `[EMAIL]`, `[AADHAAR]`, `[PAN]`) is redacted before provider requests, traces, and logs. Raw secrets are never logged or committed.
- Refund agent enforces ownership, eligibility, explicit confirmation, and transactional idempotency in deterministic application code — never relying on the LLM alone.

## Scaling to 10x Traffic

1. **Horizontal gateway scaling**: `gateway` is stateless; all hot-path coordination (RPM sliding window, budget reservations, circuit breakers, Streams queue) lives in Redis Lua scripts and PostgreSQL. Run multiple `gateway` replicas behind Nginx's dynamic DNS `upstream` (`resolve`) with zero code changes.
2. **Database & pgvector**: Add an HNSW index (`CREATE INDEX ON semantic_cache USING hnsw (embedding vector_cosine_ops)`) once cache rows exceed ~100k, use PgBouncer transaction pooling, and partition `traces` / `usage_ledger` by `created_at` month.
3. **Async worker pools**: Scale `trace-worker` horizontally inside the same Redis Streams consumer group (`tomato-trace-workers`) and tune batch size; run dedicated `eval-worker` replicas separated by priority queue.
4. **Embedding offload**: For high cache-miss QPS, move `LocalSentenceTransformer` into a dedicated batched CPU/GPU embedding microservice behind an internal gRPC/HTTP endpoint so `gateway` pods stay tiny and fast.
5. **Redis**: Enable Redis Cluster or managed Sentinel HA with AOF persistence for zero-downtime failover.

## Documentation Index

- [VERIFICATION.md](VERIFICATION.md) — Live end-to-end PASS/FAIL/BLOCKED matrix, observed metrics, and bugs fixed.
- [DEMO.md](DEMO.md) — 5-minute hackathon judge demo walkthrough.
- [deploy/aws/DEPLOY_AWS.md](deploy/aws/DEPLOY_AWS.md) — Primary cloud deployment target: AWS EC2 `c7i-flex.large` (`ap-south-1` Mumbai, Ubuntu 24.04 LTS, 64 GB encrypted `gp3`, Caddy HTTPS, cost estimate, budgets, backup/recovery).
- [deploy/oracle/DEPLOY_ORACLE.md](deploy/oracle/DEPLOY_ORACLE.md) — Alternative Always Free ARM64 deployment guide (Caddyfile reused by AWS).

## Known Limitations & Free-Tier Constraints

- Deployed live on AWS EC2 (`ap-south-1` Mumbai) at https://13-233-126-24.sslip.io behind Caddy HTTPS TLS. Provision `TOMATO_AGENT_API_KEY` and `EVAL_RUNNER_API_KEY` in `.env` on the EC2 host to enable live refund-agent chat and background evaluations.
- Blocked-topic detection uses Unicode NFKC normalization, casefolding, and word-boundary matching; it can miss paraphrased or heavily obfuscated phrasing.
- Semantic cache requires local Hugging Face weights (`all-MiniLM-L6-v2`) to be pre-cached on disk; without weights, the gateway gracefully falls back to exact-match caching.
- Free-tier provider quotas limit concurrent live LLM benchmarks and automated evaluation dataset sizes.
- Actual billed cost fields remain `null` unless real provider billing exports are ingested.
- A/B routing (`packages/tomato_shared/ab_routing.py`) and shadow traffic safety (`packages/tomato_shared/shadow.py`) are **unit-tested helper modules**, not yet wired into live gateway online comparison reports.
- `GET /api/agent/orders` serves seeded mock storefront orders for demo convenience (no real customer PII).
