#!/usr/bin/env bash
# Idempotent setup script for AWS EC2 Ubuntu 24.04 LTS (x86_64) in ap-south-1.
# Preserves existing .env and Docker volumes. Never embeds secrets or calls AWS APIs.
set -euo pipefail

if [[ "$(uname -m)" != "x86_64" ]]; then
  echo "WARNING: Expected x86_64, detected $(uname -m). Continuing anyway."
fi

echo "[1/5] Ensuring 2 GB swap file for Docker build / PyTorch headroom on 4 GiB RAM..."
if ! swapon --show | grep -q '/swapfile'; then
  if [[ ! -f /swapfile ]]; then
    sudo fallocate -l 2G /swapfile || sudo dd if=/dev/zero of=/swapfile bs=1M count=2048
    sudo chmod 600 /swapfile
    sudo mkswap /swapfile
  fi
  sudo swapon /swapfile
  grep -q '/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
  sudo sysctl -w vm.swappiness=10 >/dev/null
fi

echo "[2/5] Installing Docker Engine & Compose plugin..."
sudo apt-get update -y
sudo apt-get install -y ca-certificates curl gnupg ufw jq
if ! command -v docker >/dev/null 2>&1; then
  curl -fsSL https://get.docker.com | sudo sh
  sudo usermod -aG docker "$USER"
fi

echo "[3/5] Configuring UFW firewall (SSH, HTTP, HTTPS only; DB/Redis stay private)..."
sudo ufw allow OpenSSH
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw --force enable

echo "[4/5] Checking .env file..."
if [[ ! -f .env ]]; then
  cp .env.example .env
  chmod 600 .env
  echo "Created .env from .env.example."
  echo "Fill in POSTGRES_PASSWORD, ADMIN_API_KEY, API_KEY_PEPPER, PUBLIC_DOMAIN, GEMINI_API_KEY, GROQ_API_KEY, and ENABLE_EVAL_HOOKS before re-running this script."
  exit 0
fi
chmod 600 .env

echo "[5/5] Validating and launching Tomato AI Platform production Compose stack..."
docker compose -f docker-compose.yml -f deploy/aws/docker-compose.prod.yml config --quiet
docker compose -f docker-compose.yml -f deploy/aws/docker-compose.prod.yml up --build -d
docker compose -f docker-compose.yml -f deploy/aws/docker-compose.prod.yml ps
echo ""
echo "Check gateway readiness:"
echo "  curl -sS https://\$(grep '^PUBLIC_DOMAIN=' .env | cut -d= -f2)/healthz"
echo "  curl -sS https://\$(grep '^PUBLIC_DOMAIN=' .env | cut -d= -f2)/api/eval/providers"
