"""Application-wide async Redis client factory.

Single lazily-initialized client; reads from `settings.redis_url`. Used by
the NetSapiens token cache today and (Phase 2-v) by Celery integration.

`close_redis()` exists for clean test/lifespan shutdown; production lifespan
hooks can wire it into FastAPI's shutdown handler when the app starts using
Redis in request handlers.
"""

from __future__ import annotations

import redis.asyncio as redis_async

from app.config import settings

_client: redis_async.Redis | None = None


def get_redis() -> redis_async.Redis:
    """Return the process-wide async Redis client, initializing on first call."""
    global _client
    if _client is None:
        _client = redis_async.from_url(settings.redis_url, decode_responses=True)
    return _client


async def close_redis() -> None:
    """Tear down the Redis client (for tests and graceful shutdown)."""
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None
