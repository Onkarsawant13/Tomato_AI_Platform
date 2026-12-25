# Delivery plan and verification checklist

Tomato AI Platform is an independent repository and deployment. Work only in this repository. Checklist status must reflect actual implementation and test evidence; do not mark a feature verified based on documentation alone. Phase 1 is the current delivery boundary; later phases are retained as required work, not silently dropped.

## Phase 1 — Infrastructure and core real-provider gateway

- [x] Verify `git rev-parse --show-toplevel` is `D:\tomato-ai-platform` and `git remote -v` points to `https://github.com/Onkarsawant13/Tomato_AI_Platform.git` before editing.
- [x] Create standalone monorepo and service structure.
- [x] Document full architecture, service responsibilities, lifecycle, models, and decisions in `ARCHITECTURE.md`.
- [x] Configure Docker Compose, Nginx ingress, PostgreSQL/pgvector, Redis, health/readiness and independent startup.
- [x] Add async SQLAlchemy models/Alembic migration for teams, hashed API keys, providers and routing policies.
- [x] Implement FastAPI gateway/control-plane health/readiness.
- [x] Implement secure key generation/hash/authentication and exact evaluator team/provider endpoints.
- [x] Implemented Gemini adapter plus optional OpenAI adapter and `POST /v1/chat/completions`; free-tier Gemini/Groq defaults are tracked in the provider migration below.
- [x] Test non-streaming, incremental SSE, tools and streamed tool-call deltas; retain credential-dependent real-provider smoke tests.
- [x] Scaffold React/TypeScript dashboard with working API connection/navigation.
- [x] Add GitHub Actions, environment docs, `.env.example`, `.gitignore`, and README.
- [x] Run available test/build/Compose checks and report exact outcomes, dependencies and credentials.

## Phase 2 — Routing, resilience and evaluator chaos verification

- [x] Per-team/per-route `cheapest`, `fastest`, and `best_quality` routing; `X-Tomato-Route` selects a route and unknown routes use `default`.
- [x] Filter unconfigured, open-circuit and request-incompatible providers before ranking.
- [x] Fallback for 429, 5xx, connection failures and timeouts with bounded retries, jittered exponential backoff and an overall request deadline; 429 is not retried against the same free-tier provider.
- [x] Redis-backed closed/open/half-open circuit breakers with atomic cooldown and limited recovery probes.
- [x] Rank by estimated reference cost, observed latency with deterministic cold-start ranking, and configurable quality scores.
- [x] Ensure fallback happens before the first SSE event; never splice partial output from another provider; close streams on interruption/cancellation.
- [x] With `ENABLE_EVAL_HOOKS=true`, chaos header `X-Tomato-Chaos: fail-provider=<name>` consistently excludes the provider and leaves its global breaker state untouched. The current implementation has no response cache.
- [x] Unknown model identifiers, including `auto`, follow the resolved team/route policy; explicit configured model IDs are preferred with compatible fallback.
- [x] Evaluator hooks remain disabled by default. Phase 3 budgets and safety/guardrail enforcement are deliberately out of scope.
- [x] Authenticated admin endpoints manage team route policies and expose actual provider health observations; the dashboard reports unknown/no observation rather than fabricated metrics and permits route policy editing.
- [x] Add migration `0003_route_policies` to preserve existing team defaults while allowing multiple routes and per-provider quality scores.
- [x] Bind local ingress and database/Redis host ports to loopback; require a unique PostgreSQL password and refuse non-HTTPS admin-key submission to non-loopback hosts.

### Phase 2 verification record

| Command | Result |
| --- | --- |
| `.\.venv311\Scripts\python.exe -m pytest -q` | 41 passed, 2 live-provider tests skipped because host credentials were unavailable. Redis-backed breaker concurrency/recovery integration passed against local Redis. |
| `npm --prefix frontend run build` | Passed after the admin credential HTTPS guard; TypeScript and Vite production build completed. |
| `docker compose config --quiet` | Passed with required PostgreSQL password interpolation and loopback port bindings. |
| `docker compose up --build -d` | Passed; additive migration service completed before gateway/control-plane startup. Existing named database and Redis volumes were retained. |
| `docker compose ps` | PostgreSQL, Redis, dashboard, gateway, control plane and Nginx healthy; host-published database, Redis and ingress ports show `127.0.0.1` bindings. |
| `.\.venv311\Scripts\python.exe -m pytest -q tests\test_real_provider_smoke.py` | 2 skipped because credentials were not present in the host environment. Earlier Phase 1 container smoke verified Gemini; Groq remains unverified live until credentials are supplied. |

## Phase 3 — Budgets, rate limits and guardrails

- [x] Atomic per-key RPM enforcement in Redis (sliding window Lua script, fail-closed, Retry-After).
- [x] Per-team INR (integer micro-INR / Decimal) and token budgets preserving zero values.
- [x] Reserve estimated maximum usage before every billable attempt, including retry, fallback and schema repair.
- [x] Reconcile from actual provider-reported usage; never fabricate missing usage; conservative hold on missing/interrupted usage.
- [x] Idempotent usage ledger and durable reservation reconciliation with Redis cold-start hydration.
- [x] Configurable model pricing and currency conversion (`USD_TO_INR_RATE`); OpenAI-compatible 429 limit errors.
- [x] Redact phones, emails, Aadhaar-like and PAN-like IDs in all message fields/tool payloads before providers/traces; never log raw keys.
- [x] Configurable blocked-topic policy with Unicode NFKC normalization, casefold, and word boundaries.
- [x] JSON-schema response validation (local-only, no remote `$ref`, bounded complexity) and at most one automatic repair.
- [x] Schema-constrained streaming buffers/validates before emitting; ordinary streaming stays incremental.
- [x] Admin governance, usage ledger, and policy violation endpoints verified via pytest (56 passed, 4 skipped).

## Phase 4 — Semantic cache

- [x] Sentence Transformers local-only (`local_files_only=True`) embeddings and pgvector `Vector(384)` similarity search (with SQLite JSON fallback for unit tests).
- [x] Configurable threshold (`CACHE_SIMILARITY_THRESHOLD`) and TTL (`CACHE_TTL_SECONDS`); strict team isolation.
- [x] Exact cache before semantic lookup; prompt-version and context-aware matching (`context_hash`).
- [x] Cache identity/filter includes team ID, system messages, model/routing config, generation parameters and guardrail policy versions.
- [x] Cache hit/miss/bypass/latency/reference-saving metrics exposed via `/api/admin/cache/analytics`.
- [x] Exclude dynamic, personalized, ambiguous, multi-turn, structured-output, tool-based, streaming, chaos and identifier-specific inputs conservatively; enforce negation and numeric signature checks.
- [x] Tests cover exact hit, semantic hit, unrelated miss, negation guard, different order/batch IDs, cross-team isolation, prompt version changes, TTL expiry, and chaos bypass (59 passed, 4 skipped).
- [x] Documented in code/docs that similarity is heuristic and not a correctness guarantee.

## Phase 5 — Prompt registry and evaluations

- [x] Immutable prompt versions, strict `{var}` variable validation, instant promotion/rollback without deployment.
- [x] Resolve and record exact prompt version (`X-Tomato-Prompt-Version`) per request and cache context.
- [x] Evaluation datasets and expected outputs persisted in PostgreSQL.
- [x] Independent background `eval_worker` compares prompt versions across Gemini and Groq strictly through Tomato gateway with `X-Tomato-Cache: bypass`.
- [x] Attribution-mismatch detection prevents crediting fallback model outputs to the requested evaluation model.
- [x] Report accuracy, latency, token usage, reference INR cost and failures with no fabricated metrics (62 passed, 4 skipped).
- [x] Expose datasets, evaluations, progress and comparison results through authenticated control-plane APIs.

## Phase 6 — Trace pipeline and dashboard

- [x] Trace every request (ok, cache_hit, rate_limited, blocked, error) with request/team IDs, route, policy, provider/model, tokens, reference INR cost, latency, TTFT, gateway overhead, cache/fallback/status, guardrail decisions and prompt version.
- [x] Bounded non-blocking enqueue via `asyncio.Queue` + Redis Streams (`tomato:traces:stream`); tracing never blocks LLM response; drops increment Prometheus counters.
- [x] Independent consumer-group `trace_worker` with idempotent PostgreSQL persistence, retry count, ACK-after-persist and dead-letter stream (`tomato:traces:dlq`).
- [x] Queue backlog and dropped-event metrics; budget accounting stays independent of best-effort telemetry.
- [x] Prometheus (`/metrics`, `/api/admin/metrics/prometheus`) and dashboard endpoints show p50/p95 latency, error rate, team reference spend, token usage, request volume, cache hit rate, fallback rate and provider health.
- [x] Full multi-tab React dashboard (Overview, Governance, Cache, Prompts & Evals, Traces + Detail, API Playground) backed strictly by real API data with zero hardcoded metrics; HTTPS guard retained.

## Phase 7 — LangGraph refund agent

- [x] Separate `refund_agent` service with seeded mock orders (`ORD-1001`, `ORD-1002`, `ORD-1003`, `ORD-2001`) and tools: `get_order_details`, `check_refund_eligibility`, `issue_refund`, `get_refund_status`.
- [x] All LLM calls go exclusively through Tomato gateway's OpenAI-compatible API; verified zero direct Gemini/Groq keys or endpoints in agent source.
- [x] Application code enforces order ownership, deterministic refund eligibility, explicit user confirmation (cannot be bypassed by LLM alone), bounded iteration limit (`MAX_ITERATIONS=6`), and input validation.
- [x] Transactional, idempotent refund writes verified in `tests/test_phase7_refund_agent.py`.
- [x] Dashboard Agent tab integrated via Nginx `/api/agent/` proxy returning tool executions and gateway `X-Tomato-Request-Id` trace IDs.

## Phase 8 — Integration, load test and deployment

- [x] Cross-service wiring updated in `docker-compose.yml` (`trace-worker`, `eval-worker`, `refund-agent`, env vars); `docker compose config --quiet` exited 0.
- [x] Alembic linear migration chain verified (`0001_initial` → `0008_phase7_refund_agent`).
- [x] Reproducible 50-stream benchmark (`scripts/load_test_50_streams.py` + `infra/k6/stream_50.js`) executed with controlled synthetic fixture: **p95 gateway overhead 21.62 ms (<50 ms target), 0 errors, 437.98 rps**.
- [x] Full `README.md` updated with architecture, evaluator contracts, setup, migrations, benchmark conditions/results, security design, and limitations.
- [ ] Public HTTPS cloud deployment (requires user decision/hosting credentials; no billable cloud resources created).

## Phase 9 — Optional bonus after all mandatory requirements pass

- [x] Authenticated, read-only MCP analytics server (`services/mcp_server`) with `get_team_spend`, `get_top_spending_teams`, `get_provider_health`, `get_gateway_metrics`, and `search_traces`.
- [x] Deterministic A/B model routing assignment helper (`packages/tomato_shared/ab_routing.py`) with SHA-256 hash bucketing.
- [x] Hindi PII redaction including Devanagari digit normalization (`normalize_devanagari=True` in `packages/tomato_shared/guardrails.py`).
- [x] Shadow traffic safety helper (`packages/tomato_shared/shadow.py`) stripping all tools/streaming to prevent side effects.

## Exact automated evaluator contract

- [ ] `POST /api/eval/team` accepts omitted or empty JSON and optional `rpm`, `budget_inr`, `blocked_topics`.
- [ ] Create exactly one team and exactly one newly generated API key; return `{"api_key":"generated_key"}`. Persist only the key hash; show raw key once.
- [ ] `GET /api/eval/providers` returns exactly `{"providers":["gemini","groq"]}`.
- [ ] `POST /v1/chat/completions` accepts `Authorization: Bearer <api_key>`, `stream: true`, and tools.
- [ ] `X-Tomato-Chaos: fail-provider=<name>` fails/skips named provider consistently on each attempt and falls back to another healthy provider.
- [x] Chaos mode does not poison global circuit-breaker state. No response cache currently exists, so there is no cached output to bypass.
- [ ] Unrecognized models, especially `auto`, route using team policy.
- [ ] Evaluator hooks/chaos are enabled only by `ENABLE_EVAL_HOOKS=true`; default is disabled.
- [ ] When enabled publicly, global safety limits prevent uncontrolled spend without breaking the documented evaluator contract.
- [ ] All evaluator endpoints are reachable at the same public base URL as the gateway.

## Security and engineering acceptance

- [ ] No real credentials committed; provider credentials injected at runtime.
- [ ] Generated API keys are persisted only as hashes; no raw key in logs.
- [ ] Async I/O and reusable connection pools; explicit timeouts and bounded concurrency.
- [ ] No cross-team access; validate external input.
- [ ] Meaningful tests cover failure behavior; no fabricated results, usage, benchmarks or dashboard values.
- [ ] PostgreSQL/pgvector and Redis are the only shared data infrastructure.

## Phase 1 command record

Record command, working directory, exit status and concise output after each actual run:

| Command | Result |
| --- | --- |
| `git rev-parse --show-toplevel` | `D:\tomato-ai-platform` |
| `git remote -v` | Verified origin is `https://github.com/Onkarsawant13/Tomato_AI_Platform.git` |
| `git status --short --branch` | `code0/c-users-sawan-code0-plans-tomato-ai-platform-phase-1` with implementation files present and untracked |
| `python --version` | `.venv311`: Python 3.11.9; system `python`: Python 3.10.0 |
| `node --version` | v22.14.0 |
| `npm --version` | 10.9.2 |
| `docker --version` | Docker 28.4.0 |
| `docker compose version` | Docker Compose v2.39.2-desktop.1 |
| `python -m pytest -q` | 11 passed, 2 credential-dependent integration tests skipped |
| `npm --prefix frontend run build` | Vite build passed via `cd frontend && npm run build`; 29 modules built |
| `docker compose config --quiet` | Passed exit status 0 |
| `docker compose up --build -d` | Passed; all six application/data services started and gateway/control-plane became healthy |
| `docker compose ps` | Postgres, Redis, gateway, control-plane and dashboard showed healthy/up; Nginx was healthy after startup |
| `docker compose down` | Passed; stack stopped and removed |

## Provider migration before Phase 2

- [ ] Gemini `gemini-3.5-flash-lite` and Groq `openai/gpt-oss-20b` are the only automatic routing candidates; OpenAI adapter remains available but unregistered.
- [ ] `X-Tomato-Chaos` accepts only the enabled names `gemini` and `groq` when evaluator hooks are enabled.
- [ ] Groq compatibility tests cover endpoint, supported fields, deprecated `max_tokens` normalization, tools, SSE and provider-returned usage. Unsupported parameters and `n != 1` fail clearly; 429 responses are not retried.
- [ ] Controlled fake-provider concurrency test does not call external APIs; live provider smoke tests are credential/quota gated.
- [ ] Local Sentence Transformers runs from local model files only; no paid embedding API.
- [ ] Seed/docs store published standard rates as dated reference costs, never as actual billed costs. Sources checked 2026-12-25: [Gemini](https://aistudio.google.com/docs/models/gemini-3.5-flash-lite), [Groq](https://console.groq.com/docs/model/openai/gpt-oss-20b).
