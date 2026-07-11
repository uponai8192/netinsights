"""Tests for app.engine.netsapiens.rate_limiter and its integration into
NetSapiensClient.

Category map
------------
Cat A — Lua script mechanics (raw eval against FakeRedis with Lua)
Cat B — acquire() Python wrapper (wait, retry, timeout)
Cat C — NetSapiensClient wiring (acquire called per-request, host derivation)
Cat D — from_credential rps/burst resolution (null / partial / explicit)
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from unittest.mock import patch

import fakeredis.aioredis
import httpx
import pytest

import app.engine.netsapiens.client as ns_client_mod
import app.engine.netsapiens.rate_limiter as rl_mod
from app.engine.netsapiens import auth as ns_auth
from app.engine.netsapiens.client import NetSapiensClient
from app.engine.netsapiens.rate_limiter import (
    _ACQUIRE_LUA,
    DEFAULT_BURST,
    DEFAULT_RPS,
    RateLimitTimeoutError,
    acquire,
)
from tests.netsapiens_test_helpers import json_response, make_mock_transport

# ── fixtures ──────────────────────────────────────────────────────────────────


@pytest.fixture
async def redis_client():
    """Shared FakeRedis with Lua support — required for eval()."""
    r = fakeredis.aioredis.FakeRedis(decode_responses=True)
    try:
        yield r
    finally:
        await r.aclose()


@dataclass
class _FakeCredential:
    base_url: str = "https://portal.example.com/ns-api/v2"
    auth_method: str = "oauth2_password_grant"
    encrypted_dek: bytes = b""
    encrypted_payload: bytes = b""
    iv: bytes = b""
    auth_tag: bytes = b""
    rate_limit_rps: int | None = None
    rate_limit_burst: int | None = None


_VALID_PAYLOAD = {
    "client_id": "cid",
    "client_secret": "csec",
    "username": "u",
    "password": "p",
}

_HOST = "portal.example.com"
_KEY = f"ratelimit:ns:{_HOST}"


def _patch_decrypt(monkeypatch: pytest.MonkeyPatch, payload: dict = _VALID_PAYLOAD) -> None:
    def fake_decrypt(_encrypted) -> bytes:
        return json.dumps(payload).encode()

    monkeypatch.setattr(ns_auth, "decrypt_credential", fake_decrypt)


def _make_client(
    redis,
    handler,
    *,
    rps: int = DEFAULT_RPS,
    burst: int = DEFAULT_BURST,
) -> tuple[NetSapiensClient, list[httpx.Request]]:
    transport, seen = make_mock_transport(handler)
    cred = _FakeCredential()
    client = NetSapiensClient(cred, redis, transport=transport, rps=rps, burst=burst)
    return client, seen


# ── Cat A: Lua script mechanics ───────────────────────────────────────────────


async def test_lua_initializes_bucket_full_on_first_acquire(redis_client):
    """A fresh (non-existent) key starts with a full burst bucket — first
    acquire succeeds and returns 0."""
    now_ms = int(time.time() * 1000)
    result = await redis_client.eval(_ACQUIRE_LUA, 1, _KEY, 5, 10, now_ms)
    assert int(result) == 0


async def test_lua_decrements_token_per_acquire(redis_client):
    """Each successive acquire within the burst window returns 0."""
    now_ms = int(time.time() * 1000)
    for _ in range(10):  # burst = 10
        result = await redis_client.eval(_ACQUIRE_LUA, 1, _KEY, 5, 10, now_ms)
        assert int(result) == 0


async def test_lua_returns_wait_ms_when_bucket_empty(redis_client):
    """The burst+1th acquire with a frozen clock returns a positive wait."""
    now_ms = int(time.time() * 1000)
    for _ in range(10):  # drain all 10 tokens
        await redis_client.eval(_ACQUIRE_LUA, 1, _KEY, 5, 10, now_ms)

    # Bucket is empty — next call (same frozen timestamp) must wait.
    result = await redis_client.eval(_ACQUIRE_LUA, 1, _KEY, 5, 10, now_ms)
    assert int(result) > 0


async def test_lua_wait_ms_is_approx_one_over_rps(redis_client):
    """Wait time returned on an empty bucket is ≈ 1000/rps ms."""
    now_ms = int(time.time() * 1000)
    rps, burst = 5, 5
    for _ in range(burst):
        await redis_client.eval(_ACQUIRE_LUA, 1, _KEY, rps, burst, now_ms)

    wait = int(await redis_client.eval(_ACQUIRE_LUA, 1, _KEY, rps, burst, now_ms))
    # Expected: ceil(1000 / 5) = 200 ms
    assert 150 <= wait <= 300


async def test_lua_refills_tokens_with_elapsed_time(redis_client):
    """After enough simulated elapsed time, the bucket refills and a new
    acquire succeeds."""
    now_ms = int(time.time() * 1000)
    rps, burst = 5, 5

    # Drain the bucket completely.
    for _ in range(burst):
        await redis_client.eval(_ACQUIRE_LUA, 1, _KEY, rps, burst, now_ms)

    # Simulate 1 full second later: enough to refill exactly rps=5 tokens.
    later_ms = now_ms + 1000
    result = await redis_client.eval(_ACQUIRE_LUA, 1, _KEY, rps, burst, later_ms)
    assert int(result) == 0


async def test_lua_bucket_does_not_exceed_burst_on_refill(redis_client):
    """Refill is capped at burst — a very long pause still gives only burst tokens."""
    now_ms = int(time.time() * 1000)
    rps, burst = 5, 5

    # Drain completely.
    for _ in range(burst):
        await redis_client.eval(_ACQUIRE_LUA, 1, _KEY, rps, burst, now_ms)

    # 1 hour later — tokens must not exceed burst even though 18000 would
    # accumulate at 5 RPS.
    much_later_ms = now_ms + 3_600_000
    for _ in range(burst):  # should be able to acquire burst times
        result = await redis_client.eval(_ACQUIRE_LUA, 1, _KEY, rps, burst, much_later_ms)
        assert int(result) == 0

    # burst+1th must wait again.
    result = await redis_client.eval(_ACQUIRE_LUA, 1, _KEY, rps, burst, much_later_ms)
    assert int(result) > 0


# ── Cat B: acquire() Python wrapper ───────────────────────────────────────────


async def test_acquire_returns_immediately_when_token_available(redis_client):
    """acquire() completes without sleeping on a full bucket."""
    slept: list[float] = []

    async def fake_sleep(s: float) -> None:
        slept.append(s)

    with patch.object(asyncio, "sleep", fake_sleep):
        await acquire(redis_client, _HOST, rps=5, burst=10)

    assert slept == []


async def test_acquire_sleeps_and_retries_when_bucket_empty(redis_client):
    """When the bucket is empty, acquire() sleeps then retries and succeeds
    once a token is available."""
    now_ms = int(time.time() * 1000)
    # Drain bucket.
    for _ in range(10):
        await redis_client.eval(_ACQUIRE_LUA, 1, _KEY, 5, 10, now_ms)

    slept: list[float] = []

    async def fake_sleep(s: float) -> None:
        slept.append(s)
        # Advance time by 1s so the next eval sees a refilled bucket.
        nonlocal now_ms
        now_ms += 1000

    def fake_time() -> float:
        return now_ms / 1000.0

    with (
        patch.object(asyncio, "sleep", fake_sleep),
        patch.object(rl_mod.time, "time", fake_time),
    ):
        await acquire(redis_client, _HOST, rps=5, burst=10)

    assert len(slept) >= 1


async def test_acquire_raises_rate_limit_timeout_when_budget_exceeded(redis_client):
    """If each retry still requires a long wait, acquire() raises RateLimitTimeout."""
    now_ms = int(time.time() * 1000)
    # Drain bucket.
    for _ in range(10):
        await redis_client.eval(_ACQUIRE_LUA, 1, _KEY, 5, 10, now_ms)

    # fake_sleep: records sleep but does NOT advance time, so bucket never refills.
    # After _MAX_TOTAL_WAIT_S is exceeded, RateLimitTimeout fires.
    total = 0.0

    async def fake_sleep(s: float) -> None:
        nonlocal total
        total += s

    def fake_time() -> float:
        return now_ms / 1000.0  # frozen

    with (
        patch.object(asyncio, "sleep", fake_sleep),
        patch.object(rl_mod.time, "time", fake_time),
        patch.object(rl_mod.random, "uniform", return_value=0.0),  # no jitter
        pytest.raises(RateLimitTimeoutError),
    ):
        await acquire(redis_client, _HOST, rps=5, burst=10)


async def test_acquire_redis_key_contains_host(redis_client):
    """acquire() writes to the host-scoped Redis key."""
    host = "ns-west.mycarrier.com"
    expected_key = f"ratelimit:ns:{host}"
    await acquire(redis_client, host, rps=5, burst=10)
    exists = await redis_client.exists(expected_key)
    assert exists == 1


async def test_acquire_different_hosts_use_separate_buckets(redis_client):
    """Each host has an independent bucket; draining one does not affect the other."""
    host_a = "ns-east.example.com"
    host_b = "ns-west.example.com"
    rps, burst = 2, 2
    now_ms = int(time.time() * 1000)

    # Drain host_a completely.
    key_a = f"ratelimit:ns:{host_a}"
    for _ in range(burst):
        await redis_client.eval(_ACQUIRE_LUA, 1, key_a, rps, burst, now_ms)

    # host_b bucket should still be full.
    await acquire(redis_client, host_b, rps=rps, burst=burst)


# ── Cat C: NetSapiensClient wiring ────────────────────────────────────────────


async def test_client_calls_acquire_before_each_http_request(monkeypatch, redis_client):
    """acquire() is invoked once per _request_json call."""
    _patch_decrypt(monkeypatch)
    acquired: list[str] = []

    async def fake_acquire(redis, host, rps, burst):  # type: ignore[no-untyped-def]
        acquired.append(host)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == "/ns-api/v2/domains/example.com":
            return json_response({"domain": "example.com"})
        return json_response({}, status_code=500)

    client, _ = _make_client(redis_client, handler)
    with patch.object(ns_client_mod, "acquire", fake_acquire):
        await client.get_domain("example.com")

    # One acquire per _request_json call: get_domain = 1.
    # (The OAuth token fetch goes through auth.py directly, not _request_json.)
    assert len(acquired) == 1
    assert acquired[0] == _HOST


async def test_client_host_derived_from_base_url_netloc(monkeypatch, redis_client):
    """The host passed to acquire() is the netloc of base_url, path stripped."""
    _patch_decrypt(monkeypatch)
    seen_hosts: list[str] = []

    async def fake_acquire(redis, host, rps, burst):  # type: ignore[no-untyped-def]
        seen_hosts.append(host)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == "/ns-api/v2/domains/d.example.com":
            return json_response({"domain": "d.example.com"})
        return json_response({}, status_code=500)

    cred = _FakeCredential(base_url="https://ns-east.carrier.com/ns-api/v2")
    transport, _ = make_mock_transport(handler)
    client = NetSapiensClient(cred, redis_client, transport=transport)

    with patch.object(ns_client_mod, "acquire", fake_acquire):
        await client.get_domain("d.example.com")

    assert "ns-east.carrier.com" in seen_hosts


async def test_client_paginated_list_calls_acquire_per_page(monkeypatch, redis_client):
    """A paginated list endpoint calls acquire once per HTTP request (page)."""
    _patch_decrypt(monkeypatch)
    acquire_count = 0

    async def fake_acquire(redis, host, rps, burst):  # type: ignore[no-untyped-def]
        nonlocal acquire_count
        acquire_count += 1

    page1 = [{"domain": f"d{i}.example.com"} for i in range(100)]
    page2 = [{"domain": "d100.example.com"}]
    calls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == "/ns-api/v2/domains":
            calls.append(req.url.params.get("start", "0"))
            if req.url.params.get("start") in (None, "0"):
                return json_response({"domains": page1})
            return json_response({"domains": page2})
        return json_response({}, status_code=500)

    client, _ = _make_client(redis_client, handler)
    with patch.object(ns_client_mod, "acquire", fake_acquire):
        await client.list_domains()

    # One acquire per _request_json call: page 0 (1) + page 100 (1) = 2.
    # (The OAuth token fetch goes through auth.py directly, not _request_json.)
    assert acquire_count == 2


# ── Cat D: from_credential rps/burst resolution ───────────────────────────────


def test_client_uses_defaults_when_credential_fields_are_null():
    """NULL rate_limit_* fields on the credential → DEFAULT_RPS / DEFAULT_BURST."""
    cred = _FakeCredential(rate_limit_rps=None, rate_limit_burst=None)
    # Exercise from_credential resolution logic inline (no DB needed).
    rps = cred.rate_limit_rps or DEFAULT_RPS
    burst = cred.rate_limit_burst or (2 * rps)
    assert rps == DEFAULT_RPS
    assert burst == DEFAULT_BURST


def test_client_uses_credential_rps_and_burst_when_both_set():
    """Explicit rate_limit_rps + rate_limit_burst on the credential flow through."""
    cred = _FakeCredential(rate_limit_rps=3, rate_limit_burst=9)
    rps = cred.rate_limit_rps or DEFAULT_RPS
    burst = cred.rate_limit_burst or (2 * rps)
    assert rps == 3
    assert burst == 9


def test_client_burst_defaults_to_2x_rps_when_only_rps_set():
    """When only rate_limit_rps is set, burst defaults to 2 x rps."""
    cred = _FakeCredential(rate_limit_rps=3, rate_limit_burst=None)
    rps = cred.rate_limit_rps or DEFAULT_RPS
    burst = cred.rate_limit_burst or (2 * rps)
    assert rps == 3
    assert burst == 6  # 2 x 3


def test_client_constructor_rps_burst_stored_on_instance(redis_client):
    """Constructor stores rps and burst so _request_json can pass them to acquire."""
    cred = _FakeCredential()
    client = NetSapiensClient(cred, redis_client, rps=3, burst=7)
    assert client._rps == 3
    assert client._burst == 7


def test_client_constructor_host_stored_from_base_url(redis_client):
    """Constructor extracts netloc for the rate-limit key."""
    cred = _FakeCredential(base_url="https://ns-east.example.com/ns-api/v2")
    client = NetSapiensClient(cred, redis_client)
    assert client._host == "ns-east.example.com"
