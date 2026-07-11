"""Tests for the NetSapiens token manager — 3-step password+refresh flow."""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass

import httpx
import pytest

from app.engine.netsapiens import auth as ns_auth
from app.engine.netsapiens.auth import (
    _exchange_password_grant,
    _exchange_refresh_grant,
    _make_token_state,
    _TokenState,
    get_access_token,
)
from app.engine.netsapiens.errors import NetSapiensAuthError, NetSapiensInvalidResponse
from tests.netsapiens_test_helpers import json_response, make_mock_transport


@dataclass
class _FakeCredential:
    """Minimal PlatformCredential surrogate. The auth module reads only these
    attributes; using a fake avoids the encryption round-trip in unit tests.
    """

    id: object
    base_url: str = "https://portal.example.com"
    encrypted_dek: bytes = b""
    encrypted_payload: bytes = b""
    iv: bytes = b""
    auth_tag: bytes = b""


def _patch_decrypt(monkeypatch: pytest.MonkeyPatch, payload: dict) -> None:
    """Stub the encryption decrypt path to return a fake plaintext payload."""

    def fake_decrypt(_encrypted) -> bytes:
        return json.dumps(payload).encode("utf-8")

    monkeypatch.setattr(ns_auth, "decrypt_credential", fake_decrypt)


_VALID_PAYLOAD = {
    "client_id": "cid",
    "client_secret": "csec",
    "username": "u",
    "password": "p",
}


# ============================================================================
# _TokenState dataclass + _make_token_state factory
# ============================================================================


def test_token_state_not_expired_when_fresh():
    """A token whose monotonic expiry is in the future returns
    is_expired()=False, so cached returns from get_access_token bypass
    the network entirely.
    """
    state = _TokenState(
        access_token="abc",
        refresh_token="rt",
        expires_at=time.monotonic() + 3600,
    )
    assert state.is_expired() is False


def test_token_state_is_expired_within_skew_window():
    """expires_at is set 60s before the actual server-side expiry (the
    _EXPIRY_SKEW_SECONDS guard). A token state whose expires_at has
    already passed monotonic time is treated as expired so callers
    don't hand back a token about to die mid-request.
    """
    state = _TokenState(
        access_token="abc",
        refresh_token="rt",
        expires_at=time.monotonic() - 1,
    )
    assert state.is_expired() is True


def test_make_token_state_extracts_all_fields():
    """Successful token-issuance body shape from /ns-api/v2/tokens
    extracts access_token + refresh_token verbatim and computes
    expires_at as monotonic_now + expires_in - 60s skew.
    """
    body = {"access_token": "tok-1", "refresh_token": "rt-1", "expires_in": 3600}
    before = time.monotonic()
    state = _make_token_state(body)
    after = time.monotonic()
    assert state.access_token == "tok-1"
    assert state.refresh_token == "rt-1"
    # expires_at == monotonic_at_call + 3600 - 60 (within sampling jitter)
    assert before + 3540 <= state.expires_at <= after + 3540


def test_make_token_state_defaults_expires_in_to_3600():
    """When the upstream omits expires_in, the factory defaults to
    NetSapiens' documented 3600s lifetime.
    """
    body = {"access_token": "tok-2"}
    before = time.monotonic()
    state = _make_token_state(body)
    after = time.monotonic()
    assert state.access_token == "tok-2"
    assert state.refresh_token is None
    assert before + 3540 <= state.expires_at <= after + 3540


# ============================================================================
# _exchange_password_grant return-type contract
# ============================================================================


async def test_exchange_password_grant_returns_full_body_dict():
    """Per the Phase 2-v token-manager redesign, _exchange_password_grant
    now returns the full parsed JSON body dict — not just the
    access_token string. Caller composes the cached _TokenState via
    _make_token_state(body).
    """
    transport, seen = make_mock_transport(
        lambda req: json_response(
            {"access_token": "tok-full", "refresh_token": "rt-full", "expires_in": 7200}
        )
    )
    body = await _exchange_password_grant(
        base_url="https://portal.example.com",
        payload=_VALID_PAYLOAD,
        transport=transport,
    )
    assert isinstance(body, dict)
    assert body["access_token"] == "tok-full"
    assert body["refresh_token"] == "rt-full"
    assert body["expires_in"] == 7200
    assert len(seen) == 1


async def test_exchange_password_grant_uses_v2_endpoint_with_json_body():
    """Pins the live NetSapiens v2 token-issuance contract: POST to
    /ns-api/v2/tokens with Content-Type: application/json and the
    grant_type+credentials payload encoded as a JSON object (not
    application/x-www-form-urlencoded).

    Regression guard for the pre-existing shipped bug discovered during
    Phase 2-iv.2 Steps 10-11 setup, where the legacy /ns-api/oauth2/token
    form-encoded shape returned ``OA051 Invalid_client`` against Viirtue.
    """
    transport, seen = make_mock_transport(
        lambda req: json_response({"access_token": "tok-v2", "expires_in": 3600})
    )
    await _exchange_password_grant(
        base_url="https://portal.example.com",
        payload=_VALID_PAYLOAD,
        transport=transport,
    )
    assert len(seen) == 1
    sent = seen[0]
    assert sent.method == "POST"
    assert sent.url.path == "/ns-api/v2/tokens"
    ct = sent.headers.get("content-type", "")
    assert ct.startswith("application/json"), f"expected JSON Content-Type, got {ct!r}"
    body = json.loads(sent.content.decode("utf-8"))
    assert body == {
        "grant_type": "password",
        "client_id": "cid",
        "client_secret": "csec",
        "username": "u",
        "password": "p",
    }


# ============================================================================
# _exchange_refresh_grant — 400/401 fall-through semantics
# ============================================================================


async def test_exchange_refresh_grant_raises_on_400():
    """Refresh grant 400 surfaces as NetSapiensAuthError so the caller
    (get_access_token) catches it and falls back to a password grant.
    """
    transport, _ = make_mock_transport(
        lambda req: httpx.Response(400, json={"error": "invalid_grant"})
    )
    with pytest.raises(NetSapiensAuthError) as ei:
        await _exchange_refresh_grant(
            base_url="https://portal.example.com",
            payload=_VALID_PAYLOAD,
            refresh_token="rt-bad",
            transport=transport,
        )
    assert ei.value.status_code == 400


async def test_exchange_refresh_grant_raises_on_401():
    """Refresh grant 401 (server revoked the refresh token) also
    surfaces as NetSapiensAuthError for the same fallback path.
    """
    transport, _ = make_mock_transport(
        lambda req: httpx.Response(401, json={"error": "invalid_token"})
    )
    with pytest.raises(NetSapiensAuthError) as ei:
        await _exchange_refresh_grant(
            base_url="https://portal.example.com",
            payload=_VALID_PAYLOAD,
            refresh_token="rt-revoked",
            transport=transport,
        )
    assert ei.value.status_code == 401


async def test_exchange_refresh_grant_sends_grant_type_refresh_token():
    """Body shape contract: refresh-grant request body must use
    grant_type=refresh_token + refresh_token field; the client_id /
    client_secret are still required by NetSapiens for client auth.
    """
    transport, seen = make_mock_transport(
        lambda req: json_response({"access_token": "tok-r", "refresh_token": "rt-r"})
    )
    await _exchange_refresh_grant(
        base_url="https://portal.example.com",
        payload=_VALID_PAYLOAD,
        refresh_token="rt-in",
        transport=transport,
    )
    body = json.loads(seen[0].content.decode("utf-8"))
    assert body == {
        "grant_type": "refresh_token",
        "client_id": "cid",
        "client_secret": "csec",
        "refresh_token": "rt-in",
    }


# ============================================================================
# get_access_token — 3-step flow
# ============================================================================


async def test_get_access_token_returns_cached_when_valid(monkeypatch):
    """Step 1: a token_state with monotonic expiry in the future returns
    the cached access_token immediately. No transport call, no decrypt.
    """
    _patch_decrypt(monkeypatch, _VALID_PAYLOAD)
    cred = _FakeCredential(id=uuid.uuid4())
    cached = _TokenState(
        access_token="cached-tok",
        refresh_token="rt-x",
        expires_at=time.monotonic() + 1000,
    )
    # Transport that would fail if called — proves we didn't hit network.
    transport, seen = make_mock_transport(
        lambda req: pytest.fail(f"unexpected request to {req.url}")
    )

    token, new_state = await get_access_token(cred, cached, transport=transport)

    assert token == "cached-tok"
    # State returned is the same object so caller can keep storing it.
    assert new_state is cached
    assert len(seen) == 0


async def test_get_access_token_uses_refresh_when_expired(monkeypatch):
    """Step 2: cached + expired + refresh_token available → calls
    refresh grant; success returns new state with updated tokens.
    Password grant is NOT exercised.
    """
    _patch_decrypt(monkeypatch, _VALID_PAYLOAD)
    cred = _FakeCredential(id=uuid.uuid4())
    expired = _TokenState(
        access_token="old-tok",
        refresh_token="rt-good",
        expires_at=time.monotonic() - 1,
    )

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        assert body["grant_type"] == "refresh_token", f"expected refresh grant, got {body!r}"
        return json_response(
            {"access_token": "new-tok", "refresh_token": "rt-rotated", "expires_in": 3600}
        )

    transport, seen = make_mock_transport(handler)
    token, new_state = await get_access_token(cred, expired, transport=transport)

    assert token == "new-tok"
    assert new_state.access_token == "new-tok"
    assert new_state.refresh_token == "rt-rotated"
    assert new_state.is_expired() is False
    # Exactly one request to the refresh endpoint — no password grant fallback.
    assert len(seen) == 1


async def test_get_access_token_falls_back_to_password_when_refresh_rejected(monkeypatch):
    """Step 2 → Step 3 fall-through: refresh grant 400/401 silently
    triggers a full password grant on the next request to the same
    endpoint. Both attempts hit /ns-api/v2/tokens.
    """
    _patch_decrypt(monkeypatch, _VALID_PAYLOAD)
    cred = _FakeCredential(id=uuid.uuid4())
    expired = _TokenState(
        access_token="old-tok",
        refresh_token="rt-revoked",
        expires_at=time.monotonic() - 1,
    )

    calls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        calls.append(body["grant_type"])
        if body["grant_type"] == "refresh_token":
            return httpx.Response(401, json={"error": "invalid_token"})
        return json_response(
            {"access_token": "pwd-tok", "refresh_token": "rt-fresh", "expires_in": 3600}
        )

    transport, _ = make_mock_transport(handler)
    token, new_state = await get_access_token(cred, expired, transport=transport)

    assert token == "pwd-tok"
    assert new_state.refresh_token == "rt-fresh"
    assert calls == ["refresh_token", "password"]


async def test_get_access_token_full_password_grant_on_no_state(monkeypatch):
    """Step 3 from no-state: first-ever call (token_state=None) skips
    steps 1 and 2 entirely and goes straight to a password grant. No
    refresh attempt is made because there's no refresh_token to use.
    """
    _patch_decrypt(monkeypatch, _VALID_PAYLOAD)
    cred = _FakeCredential(id=uuid.uuid4())

    grants: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        grants.append(body["grant_type"])
        return json_response(
            {"access_token": "first-tok", "refresh_token": "rt-first", "expires_in": 3600}
        )

    transport, _ = make_mock_transport(handler)
    token, new_state = await get_access_token(cred, None, transport=transport)

    assert token == "first-tok"
    assert new_state.access_token == "first-tok"
    assert new_state.refresh_token == "rt-first"
    assert grants == ["password"]


async def test_get_access_token_no_refresh_token_skips_to_password(monkeypatch):
    """Edge case: cached + expired BUT refresh_token is None (some
    NetSapiens token responses don't ship one). Step 2 is skipped;
    Step 3 password grant fires directly.
    """
    _patch_decrypt(monkeypatch, _VALID_PAYLOAD)
    cred = _FakeCredential(id=uuid.uuid4())
    expired_no_rt = _TokenState(
        access_token="stale",
        refresh_token=None,
        expires_at=time.monotonic() - 1,
    )

    grants: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        grants.append(body["grant_type"])
        return json_response({"access_token": "new", "expires_in": 3600})

    transport, _ = make_mock_transport(handler)
    token, _ = await get_access_token(cred, expired_no_rt, transport=transport)

    assert token == "new"
    assert grants == ["password"]


async def test_get_access_token_password_grant_401_raises_auth_error(monkeypatch):
    """Step 3 password grant returning 401 (bad credentials) surfaces
    NetSapiensAuthError to the caller — distinguishable from the
    silent refresh fallback because there's no further step to fall
    back to.
    """
    _patch_decrypt(monkeypatch, _VALID_PAYLOAD)
    cred = _FakeCredential(id=uuid.uuid4())
    transport, _ = make_mock_transport(
        lambda req: httpx.Response(401, json={"error": "invalid_grant"})
    )
    with pytest.raises(NetSapiensAuthError) as ei:
        await get_access_token(cred, None, transport=transport)
    assert ei.value.status_code == 401


async def test_get_access_token_password_grant_500_raises_auth_error(monkeypatch):
    """5xx during password grant surfaces as auth-error; caller can map
    to HTTP 502 if needed since the consumer can't recover from an
    upstream-down condition during token acquisition.
    """
    _patch_decrypt(monkeypatch, _VALID_PAYLOAD)
    cred = _FakeCredential(id=uuid.uuid4())
    transport, _ = make_mock_transport(lambda req: httpx.Response(500, text="upstream down"))
    with pytest.raises(NetSapiensAuthError) as ei:
        await get_access_token(cred, None, transport=transport)
    assert ei.value.status_code == 500


async def test_get_access_token_2xx_no_access_token_raises_invalid_response(monkeypatch):
    """2xx response missing access_token surfaces as InvalidResponse,
    not AuthError — the credential isn't necessarily bad, the upstream
    is returning a malformed body.
    """
    _patch_decrypt(monkeypatch, _VALID_PAYLOAD)
    cred = _FakeCredential(id=uuid.uuid4())
    transport, _ = make_mock_transport(
        lambda req: json_response({"token_type": "Bearer", "expires_in": 3600})
    )
    with pytest.raises(NetSapiensInvalidResponse):
        await get_access_token(cred, None, transport=transport)


async def test_get_access_token_missing_required_payload_field(monkeypatch):
    """Decrypted secret payload missing one of (client_id,
    client_secret, username, password) raises AuthError before any
    network call — caught by _exchange_password_grant's validation.
    """
    _patch_decrypt(monkeypatch, {"client_id": "cid"})  # missing 3 fields
    cred = _FakeCredential(id=uuid.uuid4())
    transport, _ = make_mock_transport(lambda req: pytest.fail("should not be reached"))
    with pytest.raises(NetSapiensAuthError) as ei:
        await get_access_token(cred, None, transport=transport)
    assert "client_secret" in str(ei.value)


# ============================================================================
# _normalize_base helper (URL parsing)
# ============================================================================


async def test_normalize_base_strips_api_suffix():
    assert (
        ns_auth._normalize_base("https://portal.example.com/ns-api/v2")
        == "https://portal.example.com"
    )
    assert (
        ns_auth._normalize_base("https://portal.example.com/ns-api/v2/")
        == "https://portal.example.com"
    )
    assert ns_auth._normalize_base("https://portal.example.com/") == "https://portal.example.com"
    assert ns_auth._normalize_base("https://portal.example.com") == "https://portal.example.com"
