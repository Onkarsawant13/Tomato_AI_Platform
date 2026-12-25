# Tomato AI Platform Architecture

## Status and scope

Tomato AI Platform is an independent monorepo. Its public ingress is Nginx; Python services use FastAPI and asyncio; the frontend is React/TypeScript. PostgreSQL with pgvector is the durable relational/vector store and Redis provides bounded, atomic coordination and queues. Docker Compose is the standalone local/deployment topology.

This document records the complete target architecture. The initial implementation milestone is Phase 1 (infrastructure, Gemini/Groq free-tier gateway and evaluator contract). Components reserved for later phases are explicitly planned rather than represented by fake services or data.

## Service topology

```text
Clients / dashboard / evaluator
              |
       Nginx (public ingress)
          /             \
 Gateway API         Control plane API
   |      |             |      |
 LLMs  Redis/PG       Redis/PG  Dashboard APIs
   |      |             |
   +-- Redis Streams -- Trace worker
                     Eval worker
                     Refund agent -> Gateway API -> real providers
                     Read-only MCP analytics -> Control plane/analytics

PostgreSQL + pgvector and Redis are shared by the independent services.
```

### Responsibilities

- **Gateway** — OpenAI-compatible data plane (`POST /v1/chat/completions`), API-key authentication, request validation, policy and prompt resolution, guardrails, cache, limits/budget reservations, routing, provider calls, response formatting, and bounded trace enqueue. It must not synchronously persist best-effort telemetry.
- **Control plane** — Authenticated management and analytics APIs, evaluator endpoints, teams/keys, provider and routing configuration, prompt registry, evaluations, traces, and dashboard data. Evaluator routes share Nginx's public base URL with the gateway.
- **Trace worker** — Independent Redis Streams consumer-group worker that validates, redacts as needed, and idempotently persists traces; bounded retries and dead-letter handling; reports backlog and dropped events.
- **Eval worker** — Background evaluation jobs over datasets, expected outputs, prompt versions, and real models. Persists progress, accuracy, latency, usage, INR cost, and failures.
- **Refund agent** — LangGraph reference application with seeded mock orders. All model calls go through the gateway's OpenAI-compatible API. Application code enforces ownership, eligibility, confirmation, transactional and idempotent refund writes.
- **Frontend** — React, TypeScript, Vite, Tailwind and Recharts admin console, backed by authenticated APIs; no hardcoded fake dashboard data.
- **MCP server (bonus)** — Authenticated, read-only analytics tools; no writes to platform state.
- **Shared packages** — Typed configuration, request/response schemas, async database models/session, authentication/key hashing, common security utilities, and local-only Sentence Transformers embeddings.
- **Nginx** — Single public ingress; routes gateway and control-plane/evaluator APIs and serves or proxies dashboard assets.
- **PostgreSQL/pgvector** — Teams, key hashes, provider/routing configuration, budgets/ledger, prompts/evals, traces, and semantic cache embeddings.
- **Redis** — Atomic RPM windows, budget coordination/reservations, circuit-breaker state/probe permits, exact/semantic-cache coordination as appropriate, and Streams queues.

Each service is independently runnable and containerized. Compose health checks gate dependent services. No Kubernetes, Kafka, or extra database is needed for this topology.

## Chat request lifecycle

1. Nginx assigns/forwards request context to the gateway. The gateway validates payload size and OpenAI-compatible fields, creates a request ID, and authenticates a Bearer key by constant-time comparison against stored hashes. Team data is always scoped by the authenticated key.
2. Resolve a requested immutable prompt version and variables where applicable, the team's route policy, and generation configuration. Unknown model names, including `auto`, defer to the team's policy.
3. Apply configurable blocked-topic rules and redact phone, email, Aadhaar-like, and PAN-like identifiers from all relevant message fields and tool payloads before external provider calls or traces. Never log raw API keys.
4. Apply rate limits atomically in Redis. For eligible deterministic requests, check exact cache first, then team-scoped pgvector semantic cache using model/routing/generation/prompt/context/policy-aware keys and conservative exclusions. Cache similarity is a heuristic, not a correctness guarantee.
5. Resolve the `X-Tomato-Route` team policy (unknown routes use `default`), filter unavailable and request-incompatible providers, then rank by `cheapest`, `fastest`, or `best_quality`. Phase 3 will reserve estimated maximum team token/INR usage before every billable attempt.
6. Attempt providers using bounded retries, jittered exponential backoff, provider-specific timeouts, an overall request deadline, deadline-aware `Retry-After`, and Redis-shared closed/open/half-open circuit breakers with restricted probes. Do not retry 429 against the same free-tier provider; fallback to another enabled provider. Complete fallback before the first SSE event; never splice partial output across providers.
7. Ordinary streaming is incremental. If a JSON-schema-constrained result needs validation, buffer that response, validate it, and emit only a validated result; document this latency tradeoff. At most one automatic repair call is permitted.
8. Reconcile reservations using provider-reported usage only. Never fabricate missing token counts. Persist idempotent usage-ledger changes independently of best-effort traces; durable reconciliation handles interrupted reservations. Return OpenAI-compatible errors, including 429 for limits.
9. Enqueue a bounded trace event without blocking the LLM response. A dropped trace increments a metric and never changes budget accounting. The trace worker persists with idempotency, retries, and dead-letter handling.

### Provider defaults, pricing, and evaluator chaos behavior

Only Gemini (`gemini-3.5-flash-lite`) and Groq (`openai/gpt-oss-20b`) are registered as enabled providers by default. Groq uses the OpenAI-compatible chat completions endpoint and provider interface. The OpenAI adapter shares this transport implementation for future extensibility but is not registered and cannot be selected by automatic routing. API credentials must belong to free-tier accounts/projects; the provider APIs do not provide a reliable account-tier check to this application. On a 429, the gateway does not retry the same provider or try to bypass its quota; it can fail over to the other enabled provider, and returns a provider error if none succeed.

Team policies support named routes and three strategies. `cheapest` estimates request cost from message size and configured reference input/output rates; `fastest` ranks observed successful latency and uses deterministic Gemini-then-Groq cold-start order; `best_quality` ranks administrator-configured per-provider scores from zero to one. Explicit configured model IDs are prioritized while retaining capability-compatible alternate-provider fallback; unknown identifiers including `auto` use the resolved team/route policy. `X-Tomato-Route` selects the route, and unknown route names fall back to the team's `default`.

Provider retries, provider-specific timeout values, overall deadlines, exponential jitter and retry-after parsing are configurable through environment settings. The gateway retries transient server/connection/timeout failures within the deadline; 429 moves to another provider immediately without quota probing. Redis Lua scripts atomically maintain CLOSED/OPEN/HALF_OPEN state, consecutive and cumulative failures, successful observed latency, availability observations and fallback counts. Expired OPEN circuits admit only the configured number of recovery probes; a successful probe closes the circuit and a failed probe reopens it. Redis unavailability fails requests explicitly rather than routing without distributed protection.

Streaming prefetches the first upstream event before returning the response, so transient failure can retry or fall back before headers/events are committed. After the first event the selected provider is fixed; later failure emits a provider error event and closes the upstream iterator without `[DONE]` or cross-provider splicing. Client cancellation closes the active iterator.

Authenticated management endpoints expose teams, team route policies, and provider health under `/api/admin/*`; they require `ADMIN_API_KEY` as a Bearer token. Provider health reads only actual Redis observations: configured-but-unobserved providers remain `unknown`, latency remains absent until a successful request, and no synthetic metrics are displayed. The dashboard holds the supplied admin key in memory only and displays measured availability, circuit state, latency, failures, and fallbacks alongside editable route policy/quality settings.

Reference rates for Gemini ($0.30/$2.50 USD per million input/output tokens) and Groq ($0.17/$0.36) are the providers' published standard rates, recorded with source and as-of date in provider seed data. Google's Gemini model page lists free-tier token use as free of charge; these standard rates are not free-tier bills. Reference rates can inform cost ranking and future evaluations/budget estimates only. Actual billed amounts require provider billing data and are not currently collected; do not report reference estimates as charges. Pricing sources checked 2026-12-25: [Gemini model pricing](https://aistudio.google.com/docs/models/gemini-3.5-flash-lite), [Groq model pricing](https://console.groq.com/docs/model/openai/gpt-oss-20b).

The Sentence Transformers integration is local-only (`local_files_only=True`) and never submits embedding requests to a paid API. The model must already be present in the local model cache/path.

`ENABLE_EVAL_HOOKS` is false by default. When enabled, `X-Tomato-Chaos: fail-provider=<name>` consistently skips or fails the named provider throughout its attempts, bypasses cached output, and permits fallback to another healthy provider. Synthetic failures must not mutate global circuit-breaker state. If hooks are publicly enabled, global spend/safety limits must still preserve the documented evaluator contract.

## Data model

Core relational entities (UUID primary keys unless noted):

- `teams`: name/status, RPM and INR/token limits, blocked-topic policy, timestamps.
- `api_keys`: team FK, unique key hash and prefix for identification, created/revoked/last-used timestamps. Raw generated key is returned once and never stored.
- `providers`: canonical enabled providers (`gemini` and `groq`), endpoint/model capabilities, USD rates marked `pricing_basis=reference`, source and as-of date, and operational metadata. OpenAI remains an adapter only and is disabled in persisted/provider-routing configuration. Credentials come from secrets/environment, never database values or source control.
- `routing_policies`: team and named route scope, policy (`cheapest`, `fastest`, `best_quality`), and configured provider quality metadata.
- `usage_reservations` / `usage_ledger`: idempotency key, team/request/attempt scope, estimated reservation and provider-reported actual usage/cost, reconciliation state.
- `prompts` / `prompt_versions`: immutable version content, variable schema, active-version pointer/promotion history.
- `eval_datasets` / `eval_cases` / `evaluations` / `evaluation_results`: expected outputs, compared prompt/model pairs, progress and measured outcomes.
- `traces`: unique request ID, team and prompt version, policy/provider attempts, measured tokens/cost/timing/cache/fallback/status fields. Raw API keys and unredacted PII are not stored.
- `semantic_cache`: team, vector, normalized/context-aware fingerprint, model/config/prompt/policy versions, response, usage metadata and expiry.
- `orders` / `refunds` (reference agent): seeded mock orders, owner, eligibility/state, idempotency key, confirmation and transactional refund status.

Redis keys and streams are namespaced and bounded by retention/TTL policies. PostgreSQL tenant-owned records are always filtered by authenticated team identity; management operations require privileged authentication.

## Routing, budgets and resilience decisions

- The gateway owns provider abstraction and makes one coherent routing decision before emitting streamed content.
- Availability and request capability checks precede provider ranking. Costs come from configured reference prices; quality is administrator-configured pending later evaluation integration; latency comes from successful request observations.
- Retries are bounded by attempt count and overall deadline. Redis admits only the configured number of half-open probes atomically.
- Atomic Redis RPM checks prevent concurrent over-admission. Durable usage ledger and reconciliation—not telemetry—are authoritative for spend.
- Published standard rates are explicitly reference pricing; they are not inferred billing. Actual billing requires real provider billing data, which is not fabricated.

## Cache and safety decisions

- Exact cache lookup precedes semantic lookup. Semantic cache isolation is team-scoped and includes relevant system messages, model/routing options, generation parameters, prompt/context and policy versions.
- Semantic matching is disabled for dynamic, personalized, ambiguous, structured-output, tool-based, and identifier-specific requests; tests cover negation, changed order IDs, false hits, team isolation, and expiry.
- PII redaction runs before external provider and trace boundaries and covers message parts and tool payloads. Application validation, not the LLM alone, enforces refund ownership and eligibility.
- API keys are generated with cryptographic randomness, stored only as hashes, and shown only once. Privileged APIs are authenticated.

## Evaluation and observability

The control plane manages immutable prompt versions and datasets. The eval worker compares two prompt versions across two real models and records accuracy, latency, provider-reported token usage, INR cost, and failures. Prometheus exposes request volume, p50/p95 latency, errors, spend/tokens by team, cache hit rate, provider health, stream backlog, dropped traces, and gateway overhead. Dashboard numbers are backed by API data and measured metrics.

The optional k6 workload uses 50 concurrent streams and separates gateway overhead from external provider latency. The p95 overhead target is below 50 ms; no result is claimed until measured.

## Deployment and configuration

Docker Compose owns only Tomato services and PostgreSQL/pgvector/Redis. Nginx is the ingress; Compose binds its HTTP port and the local PostgreSQL/Redis ports to loopback so they are not remotely reachable by default. PostgreSQL startup requires a unique, nonempty `POSTGRES_PASSWORD`; no shared default is supplied. Remote deployments must terminate TLS at a trusted HTTPS reverse proxy before requests reach the local ingress, and the dashboard refuses to send the admin bearer key over HTTP to non-loopback hosts. Local environment variables are documented in `.env.example`; credentials must be injected through the environment/secret mechanism and never committed. Health/readiness endpoints distinguish process liveness from dependency readiness.

## Phases

1. **Phase 1:** standalone structure and infrastructure; database models/migration; gateway/control-plane health; exact evaluator endpoints; secure keys; real Gemini/Groq adapters with OpenAI-compatible transport and unregistered optional OpenAI adapter; authenticated non-streaming, SSE and tools; connected dashboard scaffold; tests and CI.
2. **Phase 2:** team/route policies, provider filtering/ranking, retries/fallback, Redis circuit breakers, chaos verification, authenticated admin APIs and measured health dashboard.
3. **Phase 3:** atomic RPM, budgets/reservations, usage ledger/reconciliation, PII/topic guardrails and schema validation/repair.
4. **Phase 4:** exact and conservative team-scoped local Sentence Transformers/pgvector semantic caching; no paid embedding API.
5. **Phase 5:** immutable prompt registry and background evaluation worker.
6. **Phase 6:** bounded Redis Streams trace pipeline, Prometheus and full React dashboard.
7. **Phase 7:** secure LangGraph refund agent and seeded order/refund workflow.
8. **Phase 8:** integration/failure tests, 50-stream k6 measurements and public deployment.
9. **Phase 9 (only after mandatory verification):** read-only authenticated MCP analytics, deterministic A/B routing/online metrics, Hindi PII redaction with Devanagari digit normalization. Optional shadow traffic remains separately accounted and must not execute shadow tools.
