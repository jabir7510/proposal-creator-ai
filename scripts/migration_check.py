#!/usr/bin/env python3
"""Upgrade -> downgrade -> upgrade -> drift check on a throwaway database.

Never runs against the development database: `downgrade base` drops every table.
"""

import asyncio
import os
import subprocess
import sys

import asyncpg

from app.core.config import get_settings

# Parallel worktrees set MIGRATION_CHECK_DB so checks never collide.
SCRATCH = os.environ.get("MIGRATION_CHECK_DB", "proposal_ai_migration_check")
if not SCRATCH.startswith("proposal_ai_migration_check") or not SCRATCH.replace("_", "").isalnum():
    raise SystemExit("MIGRATION_CHECK_DB must start with proposal_ai_migration_check")


async def _admin(sql: str) -> None:
    url = get_settings().database_url.get_secret_value().replace("+asyncpg", "")
    conn = await asyncpg.connect(url)
    try:
        await conn.execute(sql)
    finally:
        await conn.close()


def main() -> int:
    base = get_settings().database_url.get_secret_value()
    scratch_url = base.rsplit("/", 1)[0] + f"/{SCRATCH}"
    asyncio.run(_admin(f'DROP DATABASE IF EXISTS "{SCRATCH}" WITH (FORCE)'))
    asyncio.run(_admin(f'CREATE DATABASE "{SCRATCH}"'))
    env = {**os.environ, "DATABASE_URL": scratch_url}
    try:
        for args in (["upgrade", "head"], ["downgrade", "base"], ["upgrade", "head"], ["check"]):
            subprocess.run(["alembic", *args], check=True, env=env)  # noqa: S603, S607
    except subprocess.CalledProcessError as exc:
        print(f"migration check failed at: alembic {' '.join(exc.cmd[1:])}", file=sys.stderr)
        return 1
    finally:
        asyncio.run(_admin(f'DROP DATABASE IF EXISTS "{SCRATCH}" WITH (FORCE)'))
    print("Migrations: upgrade, downgrade and re-upgrade OK; no drift.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
