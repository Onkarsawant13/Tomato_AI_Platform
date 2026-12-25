# Tomato AI Platform

Independent AI gateway and control plane for the AccioJob AI Engineer hackathon. The platform uses FastAPI/asyncio, PostgreSQL with pgvector, Redis, Gemini and Groq provider adapters, React/TypeScript, Nginx, Prometheus and Docker Compose.

## Status

The complete target design and acceptance checklist are in [ARCHITECTURE.md](ARCHITECTURE.md) and [PLAN.md](PLAN.md). Phase 1 established the runnable gateway/control plane and infrastructure; Phase 2 adds policy routing and shared provider resilience. Phase 3 budgets and guardrails remain out of scope. No provider response, benchmark or evaluation metric is fabricated.

## Requirements

- Python 3.11+
- Node.js and npm
- Docker Engine/Desktop with Docker Compose
- Gemini and/or Groq API credentials created on free-tier accounts for live inference and provider smoke tests

Copy `.env.example` to `.env`, set a unique `POSTGRES_PASSWORD`, and add free-tier provider credentials locally. Do not commit `.env` or real credentials. Compose refuses to start PostgreSQL with an empty password; do not use a shared/documented default. Enabled integrations default to Gemini `gemini-3.5-flash-lite` and Groq `openai/gpt-oss-20b`; model identifiers and endpoints can be overridden to other compatible models. OpenAI's adapter remains in the codebase for future use, but it is not registered or eligible for routing.
Compose builds the application database URL from `POSTGRES_USER`, `POSTGRES_PASSWORD`, and `POSTGRES_DB` so service credentials remain aligned. PostgreSQL applies `POSTGRES_PASSWORD` only when a volume is initialized; changing it later does not rewrite an existing role password. Update the role password in place when rotating credentials—do not delete the volume.

Routing defaults to each team's `default` policy. Requests can select another policy using `X-Tomato-Route`; a missing or unknown route uses `default`. `cheapest` ranks with configured published reference prices and request-size estimates, `fastest` uses measured provider latency with a deterministic Gemini-then-Groq cold start, and `best_quality` uses per-route configured 0–1 quality scores. Explicitly configured model IDs are attempted first, with capability-compatible Gemini/Groq fallback.
Transient 5xx, connection failures and timeouts use bounded retries with jitter, provider-specific timeouts and an overall deadline. A 429 is not retried against the same provider; it may fall back to the other enabled free-tier provider. `Retry-After` is honored when a retry is eligible and fits the deadline. If neither provider can serve the request, the gateway returns a meaningful OpenAI-compatible error. Free-tier quotas are never bypassed, and OpenAI remains unregistered.
Groq uses its OpenAI-compatible chat endpoint: legacy `max_tokens` is normalized to `max_completion_tokens`; unsupported fields (`frequency_penalty`, `presence_penalty`, `logprobs`, `logit_bias`, `top_logprobs`, `metadata`, `store`, and `messages[].name`) and `n != 1` are rejected instead of silently ignored.

Published standard rates are maintained only as **reference costs** for relative routing/evaluation estimates and future INR-budget calculations. They are not actual billing records; actual free-tier charges may be zero within quota, and the gateway does not claim or fabricate billing data:

| Model | Reference input / 1M tokens | Reference output / 1M tokens | Source checked 2026-12-25 |
| --- | ---: | ---: | --- |
| Gemini `gemini-3.5-flash-lite` | $0.30 USD | $2.50 USD | [Google model pricing](https://aistudio.google.com/docs/models/gemini-3.5-flash-lite) |
| Groq `openai/gpt-oss-20b` | $0.17 USD | $0.36 USD | [Groq model pricing](https://console.groq.com/docs/model/openai/gpt-oss-20b) |

The Gemini figures are the published standard paid-tier rates; the same model's free-tier token usage is listed as free of charge. Groq figures are published standard model rates and do not represent a free-account bill. Provider rates and quotas can change; refresh the source/date before relying on them.

## Start the platform

From the repository root, after Phase 1 implementation:

```powershell
docker compose config --quiet
docker compose up --build -d
docker compose ps
```

For local development, Nginx, PostgreSQL, and Redis ports are bound to loopback only; they are not exposed to other machines. Nginx is available at `http://localhost`. Admin credentials are allowed over HTTP only on loopback; the dashboard refuses to send them over HTTP to non-loopback hosts. For any remote deployment, terminate TLS at a trusted HTTPS reverse proxy before exposing the application, and do not publish the internal database or Redis ports. Gateway completions use `POST /v1/chat/completions`; evaluator and control-plane APIs use the same public base URL. Evaluator chaos hooks are disabled unless `ENABLE_EVAL_HOOKS=true`.
The React dashboard is available at `http://localhost/dashboard/`. Public enabled providers are read from `/api/eval/providers`. Enter `ADMIN_API_KEY` in the dashboard to load provider-health observations and edit per-team route policies. The key is held only in page memory and sent only in authenticated admin requests. Admin APIs are `/api/admin/teams`, `/api/admin/teams/{team_id}/routing-policies`, and `/api/admin/providers/health`. Health latency, failures and fallbacks are sourced from shared Redis observations; values remain “unknown”/“no observation” until measured.

The gateway and control plane share Redis-backed CLOSED/OPEN/HALF_OPEN breakers. Cooldown expiry permits a bounded half-open probe; concurrent replicas cannot stampede recovery. Chaos requests consistently omit the named provider without mutating its shared breaker state. Streaming may retry/fallback only before the first SSE event; after that, an upstream interruption is returned as an SSE error and the gateway never splices another provider's response.

To stop the Compose services:

```powershell
docker compose down
```

## Development and verification

```powershell
python -m pytest -q
npm --prefix frontend run build
```

Run provider smoke tests only when the matching free-tier API key has been configured. The tests and documentation distinguish external credential-dependent checks from deterministic local integration tests.

On PowerShell, opt into live provider requests explicitly:

```powershell
$env:RUN_PROVIDER_SMOKE_TESTS = "true"
python -m pytest -q tests/test_real_provider_smoke.py
```

Set `GEMINI_API_KEY` and/or `GROQ_API_KEY` in the local environment first. Tests cover real completion, streaming and tool calls; only run them when free-tier quota is available.

Install `.[embeddings]` and download the configured Sentence Transformers model to the machine before use. `LocalSentenceTransformer` uses local files only and never calls a paid embedding API.

## Evaluator contract

- `POST /api/eval/team` accepts an empty body or optional `rpm`, `budget_inr`, and `blocked_topics`; creates one team and one new key; returns `{"api_key":"generated_key"}`. Only the key hash is persisted.
- `GET /api/eval/providers` returns exactly `{"providers":["gemini","groq"]}`.
- `POST /v1/chat/completions` authenticates with `Authorization: Bearer <api_key>` and supports streaming and tools.
- When evaluator hooks are enabled, `X-Tomato-Chaos: fail-provider=gemini` or `fail-provider=groq` skips the named free-tier provider and falls back without changing global breaker state. OpenAI is not a routing candidate.
- `X-Tomato-Route` selects a team route policy; unknown route names fall back to `default`.
- Admin policy/health endpoints require `Authorization: Bearer <ADMIN_API_KEY>`; unset admin credentials deny access.

See the architecture and plan for complete behavior, phased requirements and verification acceptance criteria.
