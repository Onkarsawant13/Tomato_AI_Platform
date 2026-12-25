# Tomato AI Platform

> **An enterprise-grade, OpenAI-compatible LLM gateway for multi-team AI infrastructure.**

[![CI](https://github.com/Onkarsawant13/Tomato_AI_Platform/actions/workflows/ci.yml/badge.svg)](https://github.com/Onkarsawant13/Tomato_AI_Platform/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.11+-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-async-009688?logo=fastapi&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16%20%2B%20pgvector-336791?logo=postgresql&logoColor=white)
![Redis](https://img.shields.io/badge/Redis-7%20%2B%20Streams-DC382D?logo=redis&logoColor=white)
![React](https://img.shields.io/badge/React-19%20%2B%20TypeScript-61DAFB?logo=react&logoColor=black)

---

## 1. Project Overview

Tomato AI Platform is a centralized, multi-tenant, OpenAI-compatible LLM gateway and control plane built for the **AccioJob AI Engineer Hackathon**. It consolidates LLM access across product teams behind intelligent routing, automated failover, distributed circuit breakers, atomic rate limiting and INR budget governance, PII/topic guardrails, local `pgvector` semantic caching, immutable prompt versioning, background evaluations, asynchronous Redis Streams tracing, and a LangGraph refund-resolution reference agent.

## 2. Live Demo

| Experience | URL | Auth |
| --- | --- | --- |
| **Landing Page** | https://13-233-126-24.sslip.io/ | Public |
| **Explore Demo Portal** | https://13-233-126-24.sslip.io/demo/ | Public (rate-limited) |
| **Developer Portal** | https://13-233-126-24.sslip.io/developer/ | Team API Key (self-service demo key available) |
| **Admin Console** | https://13-233-126-24.sslip.io/dashboard/ | `ADMIN_API_KEY` |
| **Gateway & Evaluator Base** | https://13-233-126-24.sslip.io | Bearer API key / Evaluator contract |
| **GitHub Repository** | https://github.com/Onkarsawant13/Tomato_AI_Platform | Public |

## 3. Problem Statement

40 product teams calling LLM providers directly creates five operational failures:
- **Unpredictable LLM bills** — no centralized quotas, reservations, or per-team spend attribution.
- **Provider outages interrupt applications** — single-provider coupling with no circuit breakers or fallback.
- **No centralized prompt version management** — prompt changes require code deployments and lack reproducible evaluation.
- **Customer PII leaks into logs** — phone numbers, emails, Aadhaar, and PAN identifiers leave the trust boundary.
- **Insufficient observability & governance** — no unified latency, error, token, fallback, or guardrail visibility.

## 4. Our Solution

One OpenAI-compatible gateway (`POST /v1/chat/completions`) that every application and agent talks to, paired with:
- A control plane for multi-team governance, API key lifecycle, prompt registry, and evaluations.
- Independent background workers for asynchronous trace persistence and prompt/model evaluations.
- Three distinct web experiences (**Explore Demo**, **Developer Portal**, **Admin Console**) so judges, engineers, and platform operators each have the right level of access.

## 5. System Architecture

```mermaid
flowchart LR
    C["Clients / Judges / Evaluators"] --> T["Caddy TLS + Nginx Ingress"]
    T -->|"/v1/*"| GW["Gateway (:8000)"]
    T -->|"/api/*"| CP["Control Plane (:8001)"]
    T -->|"/api/agent/*"| RA["Refund Agent (:8002, LangGraph)"]
    T -->|"/"| FE["React SPA (Landing / Demo / Developer / Admin)"]

    RA -->|"Exclusively via Gateway"| GW
    EW["Eval Worker (ephemeral team keys)"] -->|"Exclusively via Gateway"| GW

    GW -->|"Free-tier APIs"| P1["Gemini 3.5 Flash-Lite"]
    GW -->|"Free-tier APIs"| P2["Groq openai/gpt-oss-20b"]

    GW --> R["Redis 7 + Streams"]
    CP --> R
    R --> TW["Trace Worker (Consumer Group + DLQ)"]

    GW --> PG["PostgreSQL 16 + pgvector"]
    CP --> PG
    TW --> PG
    EW --> PG
    RA --> PG
    MCP["MCP Server (:8003, Read-Only, Internal)"] --> PG
```

## 6. Core Features

- **OpenAI Compatibility:** Drop-in `/v1/chat/completions`, `stream: true` incremental SSE, tool calling, `model: "auto"`.
- **Intelligent Routing & Resilience:** Per-team/per-route `cheapest`, `fastest`, `best_quality`; capability filtering; bounded retries with jitter & deadlines; Redis Lua `CLOSED`/`OPEN`/`HALF_OPEN` circuit breakers; pre-first-chunk streaming fallback.
- **Rate Limits & Budgets:** Atomic Redis sliding-window RPM (`Retry-After`); integer **micro-INR** (`Decimal`) & token reservations before every billable attempt (primary, retry, fallback, schema repair); durable PostgreSQL reconciliation & cold-start hydration.
- **Semantic Caching:** Local `sentence-transformers/all-MiniLM-L6-v2` (`local_files_only=True`, no paid embeddings API) + PostgreSQL `pgvector` `Vector(384)`; exact lookup before semantic; strict tenant, context-hash, polarity/negation, and numeric-token guards.
- **Guardrails & JSON Schema:** Pre-provider/pre-trace redaction (`[PHONE]`, `[EMAIL]`, `[AADHAAR]`, `[PAN]`, plus Devanagari digit normalization helper); Unicode NFKC blocked topics; local-only JSON Schema validation with at most 1 accounted repair round (buffered for schema-constrained streaming).
- **Prompt Registry & Evals:** Immutable versions, strict `{var}` validation, instant promote/rollback without restart; background `eval-worker` mints short-lived **team-scoped ephemeral API keys** (revoked in `finally:`) with cache bypass and fallback attribution-mismatch guards.
- **Async Observability:** Bounded non-blocking `asyncio.Queue` → Redis Streams → consumer-group `trace-worker` → PostgreSQL `traces` + DLQ. Backlog tracks **unprocessed `lag + pending`** (not retained `XLEN`).
- **LangGraph Refund Agent:** Zero direct provider credentials; seeded mock orders; deterministic code enforces ownership, eligibility, explicit confirmation, and transactional idempotency.

## 7. Technology Stack

- **Backend:** Python 3.11+, FastAPI, async HTTPX, SQLAlchemy 2 (async), Alembic, Pydantic Settings, JSON Schema (Draft 2020-12), LangGraph
- **Data & Coordination:** PostgreSQL 16 + `pgvector`, Redis 7 + Redis Streams (Lua scripts)
- **Embeddings:** Local Sentence Transformers (`all-MiniLM-L6-v2`, CPU PyTorch)
- **Frontend:** React 19, TypeScript, Vite 7
- **Edge & Deployment:** Caddy 2 (Let's Encrypt TLS), Nginx 1.27, Docker Compose on AWS EC2 (`ap-south-1` Mumbai)
- **Testing & CI:** Pytest, pytest-asyncio, GitHub Actions (with Redis 7 service container)

## 8. Three User Experiences

1. **Explore Demo (`/demo/`)** — Public, no login. Interactive walkthrough of routing, circuit breakers, client-side PII redaction preview, verified smoke evaluation snapshot, isolated read-only refund simulation (never mutates production orders), and a server-side rate-limited live gateway demo (`Hackathon-Public-Demo`).
2. **Developer Portal (`/developer/`)** — Team API key auth (in-memory only). Shows own-team quotas, usage ledger, traces, streaming Playground, SDK docs, and a **rate-limited self-service demo key generator** (isolated team, `5` RPM, `₹2` ref budget, `10,000` tokens, `24h` expiry).
3. **Admin Console (`/dashboard/`)** — `ADMIN_API_KEY` auth (in-memory only). All 7 tabs preserved: `Overview`, `Governance`, `Cache`, `Prompts`, `Traces`, `Playground`, `Agent` — including team creation, API key generate/revoke, eval launcher, dirty-input-safe auto-refresh, and live orders.

## 9. Quick Start Guide for Judges

1. Open **Explore Demo:** https://13-233-126-24.sslip.io/demo/ (no credentials needed).
2. Generate a restricted team key via the **Developer Portal** (`/developer/`) or evaluator API:
   ```bash
   curl -s -X POST https://13-233-126-24.sslip.io/api/eval/team \
     -H "Content-Type: application/json" \
     -d '{"rpm": 30, "budget_inr": 10, "blocked_topics": []}'
   ```
3. Send a completion with `model: "auto"`:
   ```bash
   curl -s -X POST https://13-233-126-24.sslip.io/v1/chat/completions \
     -H "Authorization: Bearer $API_KEY" -H "Content-Type: application/json" \
     -d '{"model":"auto","messages":[{"role":"user","content":"Reply READY."}]}'
   ```
4. Test incremental SSE streaming:
   ```bash
   curl -N -X POST https://13-233-126-24.sslip.io/v1/chat/completions \
     -H "Authorization: Bearer $API_KEY" -H "Content-Type: application/json" \
     -d '{"model":"auto","stream":true,"messages":[{"role":"user","content":"Count 1 2 3."}]}'
   ```
5. Test bidirectional chaos fallback *(while `ENABLE_EVAL_HOOKS=true` during judging)*:
   ```bash
   curl -i -X POST https://13-233-126-24.sslip.io/v1/chat/completions \
     -H "Authorization: Bearer $API_KEY" -H "X-Tomato-Chaos: fail-provider=gemini" \
     -H "Content-Type: application/json" \
     -d '{"model":"auto","messages":[{"role":"user","content":"Fallback test"}]}'
   ```

## 10. API Documentation

| Endpoint | Auth | Purpose |
| --- | --- | --- |
| `POST /v1/chat/completions` | Team Bearer Key | OpenAI-compatible chat, SSE, tools, `model="auto"`, `response_format` |
| `POST /api/eval/team` | Public (evaluator contract) | Create team + single hashed API key; returns `{"api_key":"..."}` |
| `GET /api/eval/providers` | Public (evaluator contract) | Returns `{"providers":["gemini","groq"]}` |
| `GET /api/public/demo/status` | Public | Non-secret demo limits & status |
| `POST /api/public/demo/key` | Public (Redis IP + global throttled) | Self-service isolated demo key (`24h` expiry) |
| `POST /api/public/demo/chat` | Public (Redis IP + global + concurrency throttled) | Restricted live demo routed via server-side `Hackathon-Public-Demo` key |
| `GET /api/team/me` | Team Bearer Key | Own team profile, quotas, cache hit rate, p50 latency |
| `GET /api/team/traces` | Team Bearer Key | Own team traces only |
| `GET /api/team/usage-ledger` | Team Bearer Key | Own team usage ledger only |
| `GET/POST /api/admin/teams` | `ADMIN_API_KEY` | List / create teams with initial API key |
| `GET/POST /api/admin/teams/{id}/api-keys` | `ADMIN_API_KEY` | List (prefix only) / generate keys |
| `POST /api/admin/teams/{id}/api-keys/{kid}/revoke` | `ADMIN_API_KEY` | Immediately revoke API key |
| `GET/PUT /api/admin/teams/{id}/routing-policies` | `ADMIN_API_KEY` | Per-team/per-route strategies & quality scores |
| `GET/PUT /api/admin/teams/{id}/governance` | `ADMIN_API_KEY` | RPM, INR/token budgets, blocked topics |
| `GET/POST /api/admin/teams/{id}/prompts` & `/promote` | `ADMIN_API_KEY` | Immutable prompts, instant promote/rollback |
| `GET/POST /api/admin/teams/{id}/eval-datasets` & `/evaluations` | `ADMIN_API_KEY` | Datasets & background evaluations |
| `GET /api/admin/metrics/overview` & `/traces` | `ADMIN_API_KEY` | Live KPIs, unprocessed backlog, trace inspector |
| `POST /api/agent/chat` & `GET /api/agent/orders` | Reference app | LangGraph refund agent & seeded mock orders |

### Python OpenAI SDK Example
```python
from openai import OpenAI

client = OpenAI(base_url="https://13-233-126-24.sslip.io/v1", api_key="YOUR_TEAM_API_KEY")
resp = client.chat.completions.create(
    model="auto",
    messages=[{"role": "user", "content": "Hello from Tomato!"}],
)
print(resp.choices[0].message.content)
```

### JavaScript OpenAI SDK Example
```javascript
import OpenAI from "openai";

const client = new OpenAI({
  baseURL: "https://13-233-126-24.sslip.io/v1",
  apiKey: process.env.TOMATO_API_KEY,
});
const resp = await client.chat.completions.create({
  model: "auto",
  messages: [{ role: "user", content: "Hello from Tomato!" }],
});
console.log(resp.choices[0].message.content);
```

### Tool-Calling Example
```bash
curl -s -X POST "https://13-233-126-24.sslip.io/v1/chat/completions" \
  -H "Authorization: Bearer $API_KEY" -H "Content-Type: application/json" \
  -d '{
    "model": "auto",
    "messages": [{"role": "user", "content": "Call get_ping with value ok."}],
    "tools": [{"type": "function", "function": {"name": "get_ping", "parameters": {"type": "object", "properties": {"value": {"type": "string"}}, "required": ["value"]}}}],
    "tool_choice": "required"
  }'
```

## 11. Mandatory Requirement Verification Matrix (M1–M8)

| ID | Requirement | Status | Evidence |
| --- | --- | --- | --- |
| M1 | OpenAI-compatible gateway, SSE streaming, tool calls | **PASS** | Live AWS HTTPS verified (`25` SSE chunks, tool calls, `model="auto"`) |
| M2 | Routing, retries, fallback, Redis circuit breakers | **PASS** | Bidirectional `X-Tomato-Chaos` fallback verified live; circuits stay `CLOSED` |
| M3 | Atomic RPM & token/INR budgets | **PASS** | Live `rpm=1 → 429 Retry-After: 60`; `budget_inr=0 → 429 insufficient_quota` |
| M4 | `pgvector` semantic cache & tenant isolation | **PASS** | Live AWS paraphrase hit (`X-Tomato-Cache: semantic`); Team B miss |
| M5 | PII redaction, blocked topics, JSON schema repair | **PASS** | Live PII `leaked=False`; blocked topic `400`; JSON schema `200`; 1-repair unit-tested |
| M6 | Prompt registry & background eval worker | **PASS** | Ephemeral team-scoped keys; live smoke eval **4/4 completed, 0 failures** |
| M7 | Async Redis Streams tracing & dashboard | **PASS** | Unprocessed backlog (`lag + pending`) = `0`; DLQ = `0`; 7-tab Admin Console |
| M8 | LangGraph refund agent (gateway-only) | **PASS** | Live 4-tool flow verified (`get_order_details` → `check_refund_eligibility` → `issue_refund` → `get_refund_status`) |

## 12. Good-to-Have and Bonus Features

- **Read-only authenticated MCP analytics server** (`services/mcp_server`): `get_team_spend`, `get_top_spending_teams`, `get_provider_health`, `get_gateway_metrics`, `search_traces`. Verified against PostgreSQL (kept internal on Docker network).
- **Hindi / Devanagari digit PII redaction** (`normalize_devanagari=True` in `guardrails.py`): unit-tested in `test_phase9_bonus.py`.
- **A/B routing & shadow traffic safety helpers** (`ab_routing.py`, `shadow.py`): **unit-tested helper modules only** — not yet wired into live online gateway comparison pipelines.

## 13. Benchmark Results

### Synthetic 50-Concurrent-Stream Load Test (`scripts/load_test_50_streams.py`)
> **Disclosure:** Measured using an in-process **controlled synthetic streaming provider** (`20 ms` first chunk, `10 ms` inter-chunk) to avoid exhausting free-tier API quotas — **not** a live 50-stream AWS benchmark.

- **Concurrency:** `50` simultaneous SSE streams | **Errors:** `0` (`0.0%`)
- **Throughput:** `437.98 req/s`
- **p50 / p95 end-to-end:** `36.27 ms` / `51.62 ms`
- **p50 / p95 gateway overhead:** **`6.27 ms` / `21.62 ms`** (target: `< 50 ms`)

### Live Smoke Evaluation (Single-Case Dataset)
> Verified across `2` prompt versions × `2` real models (`4/4` cases completed, `0` failures, `100%` accuracy on `v2` vs `0%` on `v1`). This is a **single-case pipeline smoke check**, not general model accuracy.

All costs are **reference INR costs** calculated from published standard rates (Gemini `$0.30/$2.50`, Groq `$0.17/$0.36` per 1M tokens, checked `2026-12-25`, `USD_TO_INR_RATE=84.0`) — **not** actual free-tier billed amounts.

## 14. Testing and CI

- **Latest local pytest suite:** **`79 passed, 4 skipped`** (2 live-provider smoke tests + 2 local Redis integration tests that execute automatically in GitHub Actions CI via `redis:7-alpine`).
- **Frontend build:** `npm --prefix frontend run build` (`tsc -b && vite build`).
- **CI:** Every push and PR to `main` runs Python tests (with Redis 7), portal/security tests, evaluator contract tests, and dashboard production build.

## 15. AWS Deployment Architecture

- **Host:** AWS EC2 `c7i-flex.large` (`ap-south-1` Mumbai, 2 vCPU, 4 GiB RAM, `x86_64`, Ubuntu 24.04 LTS, 64 GB encrypted `gp3` + 2 GB swap)
- **Measured idle footprint:** `~864 MiB` across all 10 services (`gateway` with loaded MiniLM: `~391 MiB`)
- **Edge:** Caddy 2 (`80/443`, automatic Let's Encrypt TLS, HSTS) → Nginx (`80` internal) → services
- **Private services:** PostgreSQL (`5432`), Redis (`6379`), and ports `8000`–`8003` are **never** exposed publicly.
- See [deploy/aws/DEPLOY_AWS.md](deploy/aws/DEPLOY_AWS.md) for cost estimates, AWS Budget alerts, backups, and teardown.

## 16. Local Docker Setup

```powershell
Copy-Item .env.example .env
# Set unique POSTGRES_PASSWORD, ADMIN_API_KEY, and free-tier GEMINI_API_KEY / GROQ_API_KEY
docker compose up --build -d
python scripts/provision_demo_team.py --write-env .env   # idempotent Hackathon-Public-Demo setup
docker compose up -d control-plane
```

## 17. Environment Configuration

See [`.env.example`](.env.example). Key variables (never commit real secrets): `POSTGRES_PASSWORD`, `REDIS_URL`, `GEMINI_API_KEY`, `GROQ_API_KEY`, `ADMIN_API_KEY`, `API_KEY_PEPPER`, `HACKATHON_DEMO_API_KEY`, `TOMATO_AGENT_API_KEY`, `ENABLE_EVAL_HOOKS` (default `false`), `USD_TO_INR_RATE`, `CACHE_SIMILARITY_THRESHOLD`, `DEFAULT_MAX_OUTPUT_TOKENS`, `MAX_OUTPUT_TOKENS_CAP`.

## 18. Security and Multi-Tenancy

- API keys use `secrets.token_urlsafe(32)`, stored only as HMAC-SHA256 digests (`API_KEY_PEPPER`), compared with `hmac.compare_digest`, with optional `expires_at`.
- Developer Portal derives authorized `team_id` strictly from the validated Bearer key — never trusts browser-supplied `team_id`.
- Admin & Developer credentials stay in page memory only (zero `localStorage`).
- Public demo endpoints enforce Redis per-IP and global quotas, concurrency caps, and 256-token output limits.
- **Evaluator-hook risk:** `ENABLE_EVAL_HOOKS=true` is intentionally enabled during hackathon judging so automated evaluators can run `X-Tomato-Chaos`. **Disable it (`ENABLE_EVAL_HOOKS=false`) after judging concludes.**

## 19. Project Directory Structure

```text
packages/tomato_shared/   Shared config, models, migrations (0001-0009), budgets, guardrails, cache, prompts, tracing
services/gateway/         FastAPI OpenAI-compatible data plane (:8000)
services/control_plane/   Admin, evaluator, team-scoped & public demo APIs (:8001)
services/trace_worker/    Redis Streams consumer-group worker + DLQ
services/eval_worker/     Background eval runner (ephemeral team-scoped keys)
services/refund_agent/    LangGraph reference agent (:8002, zero provider keys)
services/mcp_server/      Authenticated read-only analytics server (:8003)
frontend/                 Single React SPA serving /, /demo/, /developer/, /dashboard/
infra/nginx/              Nginx dynamic-DNS reverse proxy
deploy/aws/ & oracle/     Production Compose overlays, Caddy TLS, setup & backup docs
scripts/                  Demo team provisioning, 50-stream benchmark, live E2E checks
tests/                    Unit, integration, security, contract & regression suites
```

## 20. Design Decisions and Trade-offs

- **Single React SPA** for `/`, `/demo/`, `/developer/`, and `/dashboard/` — zero extra containers on the 4 GiB VM.
- **Schema-constrained streaming** buffers and validates before emitting (guaranteeing valid JSON) while ordinary streaming stays genuinely incremental.
- **Ephemeral team-scoped eval keys** avoid cross-team prompt failures without relaxing tenant isolation.
- **Conservative cache holds** on missing/interrupted usage prevent budget bypass without inventing token counts.

## 21. Known Limitations

- A/B routing and shadow traffic are helper libraries, not live online gateway comparison pipelines.
- Blocked-topic detection uses Unicode NFKC + word boundaries and can miss paraphrased obfuscations.
- Actual billed cost remains `null` until real provider billing exports are connected.
- `GET /api/agent/orders` serves seeded mock orders without auth for demo inspection (no real PII).
- Free-tier provider quotas constrain live high-concurrency benchmarks and eval dataset sizes.

## 22. Future Improvements

- Wire A/B routing & shadow traffic into live gateway telemetry and dashboard comparison charts.
- Add HNSW index on `semantic_cache.embedding` and monthly partitioning for `traces` / `usage_ledger`.
- Extract `LocalSentenceTransformer` into a dedicated batched embedding service for high miss QPS.

## 23. Demo Video and Submission Links

- **Live Deployment:** https://13-233-126-24.sslip.io
- **Demo Portal:** https://13-233-126-24.sslip.io/demo/
- **Developer Portal:** https://13-233-126-24.sslip.io/developer/
- **Admin Console:** https://13-233-126-24.sslip.io/dashboard/
- **GitHub Repository:** https://github.com/Onkarsawant13/Tomato_AI_Platform
- **Detailed Guides:** [VERIFICATION.md](VERIFICATION.md) · [DEMO.md](DEMO.md) · [deploy/aws/DEPLOY_AWS.md](deploy/aws/DEPLOY_AWS.md)

## 24. Author / Credits

Built by **Onkar Sawant** for the **AccioJob AI Engineer Hackathon**.
