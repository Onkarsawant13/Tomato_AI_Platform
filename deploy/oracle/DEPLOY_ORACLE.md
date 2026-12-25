# Oracle Cloud Always Free ARM64 Deployment Guide

Target instance: **Oracle Cloud Always Free `VM.Standard.A1.Flex`** (ARM64 / `aarch64`, Ubuntu 22.04 or 24.04, 2–4 OCPUs, 12–24 GB RAM). Zero paid resources required.

## ARM64 Image Compatibility

| Service / Image | ARM64 Support | Estimated RAM |
| --- | --- | ---: |
| `pgvector/pgvector:pg16` | Multi-arch (`linux/arm64`) | ~512 MB–1 GB |
| `redis:7-alpine` | Multi-arch (`linux/arm64`) | ~128 MB |
| `nginx:1.27-alpine` | Multi-arch (`linux/arm64`) | ~64 MB |
| `caddy:2-alpine` | Multi-arch (`linux/arm64`) | ~64 MB |
| `python:3.11-slim` (gateway + workers + agent + MCP) | Multi-arch (`linux/arm64`) | ~1.5 GB total |
| `dashboard` (`node` build → `nginx` static) | Multi-arch (`linux/arm64`) | ~32 MB |

Total peak footprint: **~2.5–3.2 GB RAM** (fits comfortably within Always Free A1 limits).

## Step-by-Step Deployment

1. **Create Always Free VM** in Oracle Cloud Console:
   - Shape: `VM.Standard.A1.Flex` (Always Free eligible), 2 OCPUs / 12 GB RAM.
   - OS: Ubuntu 22.04 or 24.04 Minimal (ARM64).
   - Assign a reserved public IPv4 (Always Free).
2. **Oracle VCN Security List ingress rules**:
   - Allow TCP `22` (restrict to your IP if possible).
   - Allow TCP `80` and `443` from `0.0.0.0/0`.
   - Do **NOT** open `5432` (PostgreSQL), `6379` (Redis), `8000`–`8003`.
3. **DNS**: Point an `A` record (e.g., `tomato.yourdomain.com`) to the VM's public IP.
4. **Clone & configure on VM**:
   ```bash
   git clone https://github.com/Onkarsawant13/Tomato_AI_Platform.git
   cd Tomato_AI_Platform
   cp .env.example .env && chmod 600 .env
   ```
   Set in `.env`:
   - `POSTGRES_PASSWORD` (unique strong secret)
   - `ADMIN_API_KEY` (strong random secret — protect admin APIs)
   - `API_KEY_PEPPER` (strong random secret — keep stable once keys exist)
   - `PUBLIC_DOMAIN=tomato.yourdomain.com`
   - `GEMINI_API_KEY` / `GROQ_API_KEY` (free-tier keys only)
   - `ENABLE_EVAL_HOOKS=false` (set `true` **only** during automated evaluation windows)
   - `DEFAULT_MAX_OUTPUT_TOKENS=512` and `MAX_OUTPUT_TOKENS_CAP=2048` (quota abuse protection)
5. **Run setup script**:
   ```bash
   chmod +x deploy/oracle/setup-oracle-vm.sh
   ./deploy/oracle/setup-oracle-vm.sh
   ```
6. **Provision internal service API keys** (dedicated keys for `eval-worker` and `refund-agent`):
   ```bash
   curl -s -X POST "https://$PUBLIC_DOMAIN/api/eval/team" -H "Content-Type: application/json" -d '{"rpm": 20, "budget_inr": 50}'
   ```
   Store the generated keys in `.env` as `EVAL_RUNNER_API_KEY` and `TOMATO_AGENT_API_KEY`, then recreate those two containers:
   ```bash
   docker compose -f docker-compose.yml -f deploy/oracle/docker-compose.prod.yml up -d eval-worker refund-agent
   ```
7. **Verify**:
   - `https://$PUBLIC_DOMAIN/healthz` → `{"status":"ok"}`
   - `https://$PUBLIC_DOMAIN/api/eval/providers` → `{"providers":["gemini","groq"]}`
   - `https://$PUBLIC_DOMAIN/dashboard/` → unlock with `ADMIN_API_KEY` over HTTPS.
   - Confirm ports `5432` and `6379` are **unreachable** from outside the VM.

## Notes
- Public deployment has **not** been provisioned automatically in this repository. No paid resources are created.
- When `ENABLE_EVAL_HOOKS=true` is enabled for judging, keep strict `DEFAULT_MAX_OUTPUT_TOKENS` / `MAX_OUTPUT_TOKENS_CAP` and monitor the dashboard's Reference Spend & Provider Health tabs.
