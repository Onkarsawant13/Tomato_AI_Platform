# Tomato AI Platform

Independent AI gateway and control plane for the AccioJob AI Engineer hackathon. The platform uses FastAPI/asyncio, PostgreSQL with pgvector, Redis, Gemini and Groq provider adapters, React/TypeScript, Nginx, Prometheus and Docker Compose.

## Status

The complete target design and acceptance checklist are in [ARCHITECTURE.md](ARCHITECTURE.md) and [PLAN.md](PLAN.md). Phase 1 establishes the runnable core gateway/control plane and infrastructure; later requirements remain explicitly tracked by phase. No provider response, benchmark or evaluation metric is fabricated.

## Requirements

- Python 3.11+
- Node.js and npm
- Docker Engine/Desktop with Docker Compose
- Gemini and/or Groq API credentials created on free-tier accounts for live inference and provider smoke tests

Copy `.env.example` to `.env` and set free-tier credentials locally. Do not commit `.env` or real credentials. Enabled integrations default to Gemini `gemini-3.5-flash-lite` and Groq `openai/gpt-oss-20b`; model identifiers and endpoints can be overridden to other compatible models. OpenAI's adapter remains in the codebase for future use, but it is not registered or eligible for routing.
Compose builds the application database URL from `POSTGRES_USER`, `POSTGRES_PASSWORD`, and `POSTGRES_DB` so service credentials remain aligned. PostgreSQL applies `POSTGRES_PASSWORD` only when a volume is initialized; changing it later does not rewrite an existing role password. Update the role password in place when rotating credentials—do not delete the volume.

When a free-tier provider returns a rate-limit error, the gateway does not retry that provider. It may try the other enabled free-tier provider as normal fallback; if neither can serve the request, it returns an error. The app cannot determine account billing tier from an API key, so use credentials/projects that are restricted to free-tier usage.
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

Nginx is the public ingress at `http://localhost`. Gateway completions use `POST /v1/chat/completions`; evaluator and control-plane APIs use the same public base URL. Evaluator chaos hooks are disabled unless `ENABLE_EVAL_HOOKS=true`.
The React dashboard is available at `http://localhost/dashboard/` and reads provider availability from `/api/eval/providers`.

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

See the architecture and plan for complete behavior, phased requirements and verification acceptance criteria.
