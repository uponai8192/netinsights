"""Per-host outbound token-bucket rate limiter for NetSapiens API calls.

Implements ARCHITECTURE.md § 11.2 and NETSAPIENS_API_SPEC.md § 5.4.

One bucket per destination host, keyed ``ratelimit:ns:{host}`` in Redis.
Acquisition is atomic via a Lua script so concurrent Celery workers share
a single counter without races.

Bucket semantics
----------------
- Tokens refill continuously at ``rps`` tokens/second, capped at ``burst``.
- A fresh (or expired) bucket starts full at ``burst`` tokens.
- Each outbound HTTP request consumes one token.
- When the bucket is empty the caller waits with exponential-jitter backoff
  until a token is available or the per-call wait budget is exceeded.

Default configuration:
- ``DEFAULT_RPS  = 15`` — 15 requests per second per destination host
- ``DEFAULT_BURST = 30`` — 2 x DEFAULT_RPS burst window

Raised from 5/10 → 15/30 on 2026-06-25 — operator validated Atlantech
sustains 15 rps without 429s, and single-mapping migrations were too
slow at 5 rps. Per-credential overrides remain the per-tenant escape
hatch when a destination platform needs a lower cap.

Per-credential overrides come from ``platform_credentials.rate_limit_rps``
and ``platform_credentials.rate_limit_burst`` (see DATA_MODEL.md § 2.4).
When both fields are NULL the defaults above apply.  When only ``rps`` is
set, ``burst`` defaults to ``2 x rps``.  When configurations for the same
host disagree across tenants the minimum wins (the enforcement key is the
host, not the tenant — see ARCHITECTURE.md § 11.2).
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from typing import Final

import redis.asyncio as redis_async

log = logging.getLogger(__name__)

# ── defaults ──────────────────────────────────────────────────────────────────

DEFAULT_RPS: Final[int] = 15
DEFAULT_BURST: Final[int] = 30  # 2 x DEFAULT_RPS

# Maximum number of bucket-acquire retries before giving up.
_MAX_RETRIES: Final[int] = 8

# Maximum cumulative sleep (across all retries) before raising RateLimitTimeout.
_MAX_TOTAL_WAIT_S: Final[float] = 10.0

# ── Lua script ────────────────────────────────────────────────────────────────

# Atomic token-bucket acquire executed via EVAL so concurrent workers share
# one counter without losing tokens to race conditions.
#
# KEYS[1]  — bucket key, e.g. "ratelimit:ns:portal.example.com"
# ARGV[1]  — refill rate in tokens/second (integer)
# ARGV[2]  — burst capacity in tokens (integer)
# ARGV[3]  — current wall-clock time in milliseconds (integer)
#
# Returns 0 on success (token acquired).
# Returns wait_ms > 0 when the bucket is empty (caller should sleep that long).
_ACQUIRE_LUA: Final[str] = """
local key     = KEYS[1]
local rate    = tonumber(ARGV[1])
local burst   = tonumber(ARGV[2])
local now_ms  = tonumber(ARGV[3])

local data    = redis.call('HMGET', key, 'tokens', 'last_ms')
local tokens  = tonumber(data[1])
local last_ms = tonumber(data[2])

-- First acquisition: initialize bucket to full burst capacity.
if tokens == nil then
    tokens  = burst
    last_ms = now_ms
end

-- Refill based on elapsed real time (continuous-token model).
local elapsed_ms = now_ms - last_ms
if elapsed_ms > 0 then
    local refill = elapsed_ms * rate / 1000.0
    tokens = math.min(tokens + refill, burst)
end

-- TTL: keep the key alive for 2x the time it takes a full bucket to drain.
local ttl_ms = math.ceil(burst / rate * 2000)

if tokens >= 1.0 then
    tokens = tokens - 1.0
    redis.call('HSET', key, 'tokens', tostring(tokens), 'last_ms', tostring(now_ms))
    redis.call('PEXPIRE', key, ttl_ms)
    return 0
else
    -- How many ms until the next token arrives?
    local wait_ms = math.ceil((1.0 - tokens) * 1000.0 / rate)
    redis.call('HSET', key, 'tokens', tostring(tokens), 'last_ms', tostring(now_ms))
    redis.call('PEXPIRE', key, ttl_ms)
    return wait_ms
end
"""


# ── public exception ──────────────────────────────────────────────────────────


class RateLimitTimeoutError(Exception):
    """Token-bucket acquisition exceeded the configured wait budget.

    Raised by :func:`acquire` when the total time spent sleeping across
    retries would exceed ``_MAX_TOTAL_WAIT_S``.  The caller (migration
    engine / Celery task) should treat this as a transient, recoverable
    failure and retry the entire preflight run after a longer back-off.
    """


# ── public API ────────────────────────────────────────────────────────────────


async def acquire(
    redis: redis_async.Redis,
    host: str,
    rps: int = DEFAULT_RPS,
    burst: int = DEFAULT_BURST,
) -> None:
    """Acquire one token from the per-host bucket, blocking if necessary.

    Runs the Lua acquire script against Redis.  If the bucket is empty,
    sleeps for the returned wait duration (plus uniform jitter up to 50 %)
    and retries.  Raises :class:`RateLimitTimeout` if the cumulative sleep
    would exceed :data:`_MAX_TOTAL_WAIT_S`.

    Parameters
    ----------
    redis:
        Shared async Redis client (one per worker process).
    host:
        Destination host (netloc from ``platform_credentials.base_url``),
        e.g. ``"portal.example.com"``.
    rps:
        Refill rate in tokens per second.  Defaults to :data:`DEFAULT_RPS`.
    burst:
        Maximum bucket capacity.  Defaults to :data:`DEFAULT_BURST`.

    Raises
    ------
    RateLimitTimeoutError
        Cumulative wait would exceed :data:`_MAX_TOTAL_WAIT_S`.
    """
    key = f"ratelimit:ns:{host}"
    total_waited_s = 0.0

    for attempt in range(_MAX_RETRIES + 1):
        now_ms = int(time.time() * 1000)
        result = await redis.eval(_ACQUIRE_LUA, 1, key, rps, burst, now_ms)
        wait_ms = int(result)

        if wait_ms == 0:
            log.debug("rate_limit.acquired host=%s attempt=%d", host, attempt)
            return

        # Add full-jitter: sleep between wait_ms and wait_ms * 1.5.
        jitter_ms = random.uniform(0, wait_ms * 0.5)
        sleep_s = (wait_ms + jitter_ms) / 1000.0

        if total_waited_s + sleep_s > _MAX_TOTAL_WAIT_S:
            raise RateLimitTimeoutError(
                f"Rate limit for host {host!r} exceeded wait budget "
                f"({_MAX_TOTAL_WAIT_S:.0f}s); "
                f"already waited {total_waited_s:.2f}s, next wait {sleep_s:.2f}s"
            )

        log.debug(
            "rate_limit.waiting host=%s wait_ms=%d attempt=%d",
            host,
            wait_ms,
            attempt,
        )
        await asyncio.sleep(sleep_s)
        total_waited_s += sleep_s

    raise RateLimitTimeoutError(
        f"Rate limit for host {host!r} not cleared after {_MAX_RETRIES} retries"
    )
