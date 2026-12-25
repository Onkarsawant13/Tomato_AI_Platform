"""Idempotent provisioning script for the dedicated Hackathon-Public-Demo team.

Usage:
  python scripts/provision_demo_team.py [--write-env .env]

Guarantees:
- Never creates duplicate teams (looks up Team.name == 'Hackathon-Public-Demo').
- Hashes API key using API_KEY_PEPPER and existing create_api_key() helper.
- Never prints raw API keys to stdout/logs.
"""

from __future__ import annotations

import argparse
import asyncio
import pathlib
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tomato_shared.db import SessionFactory, engine
from tomato_shared.models import ApiKey, RoutingPolicy, Team
from tomato_shared.security import create_api_key
from tomato_shared.settings import get_settings

DEMO_TEAM_NAME = "Hackathon-Public-Demo"
DEMO_RPM = 5
DEMO_BUDGET_INR = Decimal("2")
DEMO_TOKEN_BUDGET = 10_000
DEMO_STRATEGY = "cheapest"


async def ensure_hackathon_demo_team(session: AsyncSession, pepper: str) -> tuple[Team, str | None, bool]:
    """Idempotently ensure Hackathon-Public-Demo exists.

    Returns (team, newly_generated_raw_key_or_None, created_bool).
    """
    existing = await session.scalar(select(Team).where(Team.name == DEMO_TEAM_NAME))
    if existing is not None:
        return existing, None, False

    raw_key, key_hash, key_prefix = create_api_key(pepper)
    team = Team(
        name=DEMO_TEAM_NAME,
        rpm_limit=DEMO_RPM,
        budget_inr=DEMO_BUDGET_INR,
        token_budget=DEMO_TOKEN_BUDGET,
        blocked_topics=["medical advice", "insider trading", "self-harm"],
    )
    session.add(team)
    await session.flush()
    session.add(ApiKey(team_id=team.id, key_hash=key_hash, key_prefix=key_prefix))
    session.add(RoutingPolicy(team_id=team.id, route="default", strategy=DEMO_STRATEGY))
    await session.commit()
    return team, raw_key, True


def _write_env_var(env_path: pathlib.Path, key: str, value: str) -> None:
    lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
    replaced = False
    for idx, line in enumerate(lines):
        if line.startswith(f"{key}="):
            lines[idx] = f"{key}={value}"
            replaced = True
            break
    if not replaced:
        lines.append(f"{key}={value}")
    env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


async def _main(write_env: str | None) -> None:
    settings = get_settings()
    try:
        async with SessionFactory() as session:
            team, raw_key, created = await ensure_hackathon_demo_team(session, settings.api_key_pepper)
            if created and raw_key:
                print(
                    f"CREATED team={team.name} id={team.id} "
                    f"rpm={team.rpm_limit} budget_inr={team.budget_inr} token_budget={team.token_budget}"
                )
                if write_env:
                    _write_env_var(pathlib.Path(write_env), "HACKATHON_DEMO_API_KEY", raw_key)
                    print(f"Wrote HACKATHON_DEMO_API_KEY to {write_env} (raw key not printed).")
                else:
                    print("Pass --write-env .env to store HACKATHON_DEMO_API_KEY safely without printing it.")
            else:
                print(f"EXISTS team={team.name} id={team.id} (no duplicate created)")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--write-env", default=None, help="Path to .env file to update with HACKATHON_DEMO_API_KEY")
    args = parser.parse_args()
    asyncio.run(_main(args.write_env))
