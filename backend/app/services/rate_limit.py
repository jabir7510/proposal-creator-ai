"""Fixed-window rate limiting in Redis. Fails closed if Redis is unavailable."""

import time
from functools import lru_cache
from typing import Protocol

import structlog
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import get_settings
from app.core.errors import RateLimitedError, ServiceUnavailableError

log = structlog.get_logger("rate_limit")


class RateLimiter(Protocol):
    async def hit(self, key: str, limit: int, window_seconds: int) -> bool:
        """Records one attempt; returns False when the limit is exceeded."""


class RedisRateLimiter:
    def __init__(self, client: Redis) -> None:
        self.client = client

    async def hit(self, key: str, limit: int, window_seconds: int) -> bool:
        bucket = f"rl:{key}:{int(time.time() // window_seconds)}"
        try:
            async with self.client.pipeline(transaction=True) as pipe:
                pipe.incr(bucket)
                pipe.expire(bucket, window_seconds)
                count, _ = await pipe.execute()
        except RedisError as exc:
            log.error("rate_limiter_unavailable", error=type(exc).__name__)
            raise ServiceUnavailableError("Service temporarily unavailable") from exc
        return int(count) <= limit


class MemoryRateLimiter:
    """For tests."""

    def __init__(self) -> None:
        self.counts: dict[str, int] = {}

    async def hit(self, key: str, limit: int, window_seconds: int) -> bool:
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key] <= limit


@lru_cache
def get_rate_limiter() -> RateLimiter:
    return RedisRateLimiter(Redis.from_url(get_settings().redis_url.get_secret_value()))


async def enforce(limiter: RateLimiter, key: str, limit: int, window_seconds: int) -> None:
    if not await limiter.hit(key, limit, window_seconds):
        raise RateLimitedError("Too many attempts. Please wait and try again.")
