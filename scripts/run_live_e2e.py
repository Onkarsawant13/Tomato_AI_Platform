"""Helper to load runtime keys from .env (never printing secrets) and run live_e2e_verify.py + MCP check."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import pathlib
import subprocess
import sys


def load_env(path: pathlib.Path) -> dict[str, str]:
    vals: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.strip().startswith("#"):
            k, v = line.split("=", 1)
            vals[k.strip()] = v.strip()
    return vals


def main() -> None:
    vals = load_env(pathlib.Path(".env"))
    env = dict(os.environ)
    env["ADMIN_API_KEY"] = vals.get("ADMIN_API_KEY", "")
    env["EVAL_RUNNER_API_KEY"] = vals.get("EVAL_RUNNER_API_KEY", "")
    env["BASE_URL"] = "http://localhost"

    pepper = vals.get("API_KEY_PEPPER", "")
    eval_key = vals.get("EVAL_RUNNER_API_KEY", "")
    if eval_key:
        digest = hmac.new(pepper.encode(), eval_key.encode(), hashlib.sha256).hexdigest()
        sql = f"SELECT team_id FROM api_keys WHERE key_hash='{digest}';"
        tid = subprocess.check_output(
            [
                "docker", "compose", "exec", "-T", "postgres",
                "psql", "-U", vals.get("POSTGRES_USER", "tomato"),
                "-d", vals.get("POSTGRES_DB", "tomato"),
                "-t", "-A", "-c", sql,
            ],
            text=True,
        ).strip()
        env["EVAL_RUNNER_TEAM_ID"] = tid

    subprocess.run([sys.executable, "scripts/live_e2e_verify.py"], env=env, check=False)

    # Also test MCP server directly inside its container (authenticated read-only query!)
    print("\n--- MCP ANALYTICS CHECK ---", flush=True)
    mcp_script = (
        "import urllib.request, json, os; "
        "req = urllib.request.Request("
        "'http://127.0.0.1:8003/tools/get_top_spending_teams', "
        "data=json.dumps({'arguments': {'days': 1, 'limit': 5}}).encode(), "
        "headers={'Content-Type': 'application/json', 'Authorization': 'Bearer ' + os.environ['ADMIN_API_KEY']}"
        "); "
        "print(urllib.request.urlopen(req).read().decode())"
    )
    out = subprocess.check_output(
        ["docker", "compose", "exec", "-T", "mcp-server", "python", "-c", mcp_script],
        text=True,
    ).strip()
    print("[PASS] #15 MCP get_top_spending_teams:", out, flush=True)


if __name__ == "__main__":
    main()
