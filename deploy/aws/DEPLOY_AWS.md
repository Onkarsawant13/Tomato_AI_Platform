# AWS EC2 Deployment Guide (`ap-south-1` Mumbai)

Target configuration:
- **Region:** `ap-south-1` (Mumbai)
- **Instance:** `c7i-flex.large` (2 vCPUs, 4 GiB RAM, `x86_64`) — *verify availability & credit eligibility in your console before launching*
- **OS:** Ubuntu Server 24.04 LTS (HVM, `x86_64`)
- **Storage:** 64 GB `gp3` **encrypted** EBS root volume (`3,000` IOPS / `125` MB/s baseline)
- **Reverse Proxy / TLS:** Caddy (`deploy/oracle/Caddyfile`, reused) with free DNS hostname (`sslip.io` or DuckDNS — **no domain purchase required**)
- **Architecture:** All 10 existing Docker Compose services (`postgres`, `redis`, `gateway`, `control-plane`, `trace-worker`, `eval-worker`, `refund-agent`, `mcp-server`, `dashboard`, `nginx`) + `caddy`. **Zero** managed AWS databases/queues/load balancers.

---

## 1. Pre-Launch Checklist (DO THIS FIRST in AWS Console)

I cannot access your AWS account directly (`aws` CLI is not configured in this workspace). Please verify manually before launching:

1. **Account Plan & Credit Expiration** (`AWS Billing and Cost Management` → `Credits`):
   - Confirm your **$100 credit** balance is `Active` and check its **expiration date**.
   - Confirm you are **NOT** upgrading to a paid plan that removes free-tier protections unintentionally.
   - Verify **Service coverage**: standard AWS promotional/Free Tier credits cover EC2 On-Demand (`c7i-flex.large`), EBS (`gp3`), and public IPv4 — confirm in the credit's "Applicable products" list.
2. **Create AWS Budget Alerts** (`Billing and Cost Management` → `Budgets` → `Create budget`):
   - Choose **Cost budget** → Monthly budget **`$100.00`** (include credits filter unchecked so you track *gross* burn against your $100 credit!).
   - Configure email alert thresholds at:
     - **25% (`$25`)** — early awareness
     - **50% (`$50`)** — half credit consumed
     - **75% (`$75`)** — plan teardown or stop overnight
     - **90% (`$90`)** — immediate action to avoid out-of-pocket charges
   - *(Optional)* Create a second **Zero-out-of-pocket** budget (after credits applied, threshold **`$1.00`**) so you are warned immediately if anything ever bills outside credits.

## 2. Estimated Monthly Cost (`ap-south-1` Mumbai, Published On-Demand Estimates)

> Rates below are published AWS On-Demand estimates (excluding GST/local taxes). Actual charges depend on exact usage, hours running, and applicable Free Tier allowances.

| Resource | Calculation (730 hrs/month) | Est. Monthly (USD) |
| --- | --- | ---: |
| EC2 `c7i-flex.large` (`2 vCPU, 4 GiB, x86_64`) | `$0.0848/hr × 730 hr` | **`~$61.90`** |
| EBS `gp3` 64 GB encrypted root volume | `64 GB × $0.096/GB-mo` | **`~$6.14`** |
| Public IPv4 address (1 attached) | `$0.005/hr × 730 hr` | **`~$3.65`** |
| Outbound data transfer (hackathon < 10 GB) | First **100 GB/mo** free globally | **`$0.00`** |
| **Total 24/7 Gross Estimate** | | **`~$71.69 / month`** |

- **`$100` credit runway (24/7):** roughly **~42 days (~1.39 months)** assuming zero other AWS resources.
- **Stretch credits further:** **Stop** the EC2 instance when not demoing/evaluating (compute pauses; only EBS `~$6.14/mo` + Elastic IP `$3.65/mo` accrue while stopped).

### Memory Sizing Verification
Measured actual idle RAM across all 10 containers via `docker stats`: **`~864 MiB` total** (`gateway` with loaded `all-MiniLM-L6-v2` = `391 MiB`). Hard `mem_limit` caps in `deploy/aws/docker-compose.prod.yml` fit within a `4 GiB` RAM host, and `setup-aws-vm.sh` adds a **2 GB swap file** for Docker build/PyTorch spike safety.

---

## 3. Launch EC2 Instance (Console Steps)

Go to **EC2 → Region: `ap-south-1` (Mumbai) → Launch instance**:

1. **Name:** `tomato-ai-platform`
2. **AMI:** **Ubuntu Server 24.04 LTS (HVM)**, architecture **`64-bit (x86)`**
3. **Instance type:** `c7i-flex.large` *(confirm availability in Mumbai; fallback if unavailable: `t3.medium`, 2 vCPU / 4 GiB)*
4. **Key pair:** Create a new **ED25519** key pair (`.pem`), save safely locally (**never commit it!**).
5. **Network settings (Security Group):**
   - Enable **Auto-assign public IP** (or allocate 1 Elastic IP if you want a permanent IP across restarts — remember `$0.005/hr` applies to 1 IP either way, never leave an *unassociated* Elastic IP sitting around).
   - **Inbound rules:**
     - **SSH (TCP `22`)** → Source: **`My IP`** (NOT `0.0.0.0/0`)
     - **HTTP (TCP `80`)** → Source: `0.0.0.0/0` (Let's Encrypt challenge + HTTPS redirect)
     - **HTTPS (TCP `443`)** → Source: `0.0.0.0/0`
     - **DO NOT** open `5432` (PostgreSQL), `6379` (Redis), `8000`–`8003`.
   - **Outbound rules:** Default allow all (needed for Gemini/Groq APIs, Docker pulls, Let's Encrypt).
6. **Configure storage:**
   - **64 GiB**, **`gp3`**, **Encrypted: Yes** (default AWS-managed `aws/ebs` KMS key — zero extra KMS fee).
7. **Advanced details:**
   - **Metadata version:** `V2 only (token required)` (IMDSv2 hardening).
8. Click **Launch instance** and note its **Public IPv4 address** (e.g., `13.232.45.67`).

## 4. Free DNS Hostname (No Domain Purchase)

Pick one free option pointing to your EC2 public IP:
- **Zero-signup `sslip.io`:** replace dots with dashes → e.g. `13-232-45-67.sslip.io` *(resolves automatically to `13.232.45.67` and works with Caddy Let's Encrypt TLS!)*
- **Free DuckDNS subdomain:** register `tomato-demo.duckdns.org` pointing to your EC2 public IP.

Verify DNS resolves:
```bash
nslookup 13-232-45-67.sslip.io
```

## 5. SSH, Configure `.env` & Deploy

```bash
# From your local terminal (PowerShell / bash):
chmod 400 /path/to/tomato-key.pem   # Windows: restrict key ACL via icacls if needed
ssh -i /path/to/tomato-key.pem ubuntu@<EC2_PUBLIC_IP>

# On the EC2 instance:
git clone https://github.com/Onkarsawant13/Tomato_AI_Platform.git
cd Tomato_AI_Platform
git checkout v1.0.0

chmod +x deploy/aws/setup-aws-vm.sh
./deploy/aws/setup-aws-vm.sh   # first run creates .env with chmod 600 and exits
```

Edit `.env` (`nano .env`) — **never commit `.env`**:
```env
POSTGRES_PASSWORD=<generate-unique-strong-password>
ADMIN_API_KEY=<generate-strong-admin-key>
API_KEY_PEPPER=<generate-strong-pepper>
PUBLIC_DOMAIN=<your-sslip-io-or-duckdns-hostname>

GEMINI_API_KEY=<your-free-tier-gemini-key>
GROQ_API_KEY=<your-free-tier-groq-key>

# Enable evaluator chaos hooks ONLY for evaluation/judging deployment:
ENABLE_EVAL_HOOKS=true
# Quota-abuse guards (preserves evaluator contract):
DEFAULT_MAX_OUTPUT_TOKENS=512
MAX_OUTPUT_TOKENS_CAP=2048
```

Generate strong random secrets right on the VM:
```bash
openssl rand -urlsafe -base64 24 2>/dev/null || python3 -c "import secrets; print(secrets.token_urlsafe(24))"
```

Re-run setup to validate and launch all 11 containers (10 app/data services + Caddy TLS):
```bash
./deploy/aws/setup-aws-vm.sh
```
*(If Docker group permission wasn't active in the first SSH session, log out and SSH back in once, or run `newgrp docker`.)*

Provision dedicated API keys for `eval-worker` and `refund-agent`:
```bash
curl -sS -X POST "https://$PUBLIC_DOMAIN/api/eval/team" -H "Content-Type: application/json" -d '{"rpm": 30, "budget_inr": 50}'
```
Save the two returned keys into `.env` as `EVAL_RUNNER_API_KEY` and `TOMATO_AGENT_API_KEY`, then recreate those two workers:
```bash
docker compose -f docker-compose.yml -f deploy/aws/docker-compose.prod.yml up -d eval-worker refund-agent
```

## 6. Backup & Recovery

1. **PostgreSQL logical backup** (consistent, preserves pgvector embeddings, ledger, prompts, evals, traces, orders):
   ```bash
   mkdir -p ~/backups && chmod 700 ~/backups
   docker compose exec -T postgres pg_dump -U tomato -Fc tomato > ~/backups/tomato-$(date -u +%Y%m%dT%H%M%SZ).dump
   ```
2. **PostgreSQL restore** (into a healthy Postgres container):
   ```bash
   docker compose exec -T postgres pg_restore -U tomato -d tomato --clean --if-exists < ~/backups/tomato-<timestamp>.dump
   ```
3. **Redis AOF snapshot**:
   ```bash
   docker compose exec -T redis redis-cli BGSAVE
   docker cp $(docker compose ps -q redis):/data/appendonlydir ~/backups/redis-$(date -u +%Y%m%dT%H%M%SZ)
   ```
4. **Caddy TLS certificates**: Stored in Docker volume `caddy_data`; keep intact across upgrades (`never run docker compose down -v`).
5. **EBS Snapshot (optional)**: Take a snapshot in EC2 → EBS before major upgrades (~`$0.05/GB-month` in `ap-south-1`).

## 7. Security & Clean Teardown

- Verify PostgreSQL (`5432`) and Redis (`6379`) are **closed externally** (`nc -vz <EC2_PUBLIC_IP> 5432` must fail/timeout).
- Switch `ENABLE_EVAL_HOOKS=false` after automated evaluation concludes (`docker compose -f docker-compose.yml -f deploy/aws/docker-compose.prod.yml up -d gateway`).
- **After the hackathon**, stop or **Terminate** the EC2 instance (with "Delete on termination" checked on EBS if no longer needed) and release any Elastic IP so zero credit burn continues.
