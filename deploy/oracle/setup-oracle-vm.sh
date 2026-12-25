#!/usr/bin/env bash
# Idempotent setup script for Oracle Cloud Always Free ARM64 Ubuntu 22.04/24.04 VM.
# Does NOT provision paid cloud resources or embed secrets.
set -euo pipefail

if [[ "$(uname -m)" != "aarch64" ]]; then
  echo "WARNING: Expected aarch64 (ARM64), detected $(uname -m). Continuing anyway."
fi

echo "[1/4] Updating packages and installing Docker..."
sudo apt-get update -y
sudo apt-get install -y ca-certificates curl gnupg ufw
if ! command -v docker >/dev/null 2>&1; then
  curl -fsSL https://get.docker.com | sudo sh
  sudo usermod -aG docker "$USER"
fi

echo "[2/4] Configuring UFW firewall (SSH, HTTP, HTTPS only; DB/Redis stay private)..."
sudo ufw allow OpenSSH
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw --force enable

echo "[3/4] Checking .env file..."
if [[ ! -f .env ]]; then
  cp .env.example .env
  chmod 600 .env
  echo "Created .env from .env.example. Fill in POSTGRES_PASSWORD, ADMIN_API_KEY, PUBLIC_DOMAIN, and free-tier provider keys before starting."
  exit 0
fi
chmod 600 .env

echo "[4/4] Validating and launching production Compose stack..."
docker compose -f docker-compose.yml -f deploy/oracle/docker-compose.prod.yml config --quiet
docker compose -f docker-compose.yml -f deploy/oracle/docker-compose.prod.yml up --build -d
docker compose -f docker-compose.yml -f deploy/oracle/docker-compose.prod.yml ps
