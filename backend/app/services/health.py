import asyncio
from collections.abc import Awaitable, Callable

import structlog
from redis.asyncio import Redis
from sqlalchemy import text

from app.core.config import get_settings
from app.db.session import get_engine

log = structlog.get_logger("health")
Check = Callable[[], Awaitable[None]]


async def check_database() -> None:
    async with get_engine().connect() as conn:
        await conn.execute(text("SELECT 1"))


async def check_redis() -> None:
    client = Redis.from_url(get_settings().redis_url.get_secret_value())
    try:
        await client.ping()
    finally:
        await client.aclose()


def default_checks() -> dict[str, Check]:
    return {"database": check_database, "redis": check_redis}


async def run_checks(checks: dict[str, Check], limit_seconds: float = 3.0) -> dict[str, str]:
    async def run(name: str, check: Check) -> tuple[str, str]:
        try:
            async with asyncio.timeout(limit_seconds):
                await check()
        except Exception as exc:
            # The error type is logged; messages can contain connection strings.
            log.warning("dependency_unavailable", dependency=name, error=type(exc).__name__)
            return name, "unavailable"
        return name, "ok"

    return dict(await asyncio.gather(*(run(n, c) for n, c in checks.items())))
