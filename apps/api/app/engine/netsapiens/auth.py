"""NetSapiens v2 token manager — password grant + refresh grant fallback.

Three-step token acquisition (per-NetSapiensClient-instance, in-memory):

  1. Cached + not expired  → return immediately (no network call).
  2. Cached + expired + refresh_token available → attempt refresh grant
     against ``/ns-api/v2/tokens``. Success returns a new ``_TokenState``;
     400/401 falls through to step 3.
  3. Full password grant against ``/ns-api/v2/tokens`` (always the
     fallback). Decrypts the stored secret payload on each call.

The caller (typically ``NetSapiensClient``) holds the ``_TokenState`` and
passes it back on the next call. State is per-client-instance and lives
in process memory only — restart triggers a fresh password grant.

Phase 2-v upgrade path: a Redis-backed shared token cache replacing the
in-memory state is banked for when the async runner ships and multiple
worker processes need to share a token.

Failure modes:
  - Refresh grant 400/401 → caller silently falls back to password grant.
  - Password grant 401/403 → raise ``NetSapiensAuthError`` (credential issue).
  - Either grant 5xx → raise ``NetSapiensAuthError`` (upstream issue).
  - Timeout → raise ``NetSapiensTimeout``.
  - Plaintext secret payload lives only in scope; ``del`` after use
    (mirrors the discipline in ``app/services/credentials.py``).

Plaintext secrets NEVER hit logs or disk.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from app.engine.netsapiens.errors import (
    NetSapiensAuthError,
    NetSapiensInvalidResponse,
    NetSapiensTimeout,
)
from app.engine.netsapiens.paths import NS_API_BASE, NS_TOKEN_PATH
from app.models.platform_credential import PlatformCredential
from app.services.encryption import EncryptedCredential, decrypt_credential

log = logging.getLogger(__name__)

# Buffer below the NetSapiens default 3600s token lifetime: treat a token
# as expired this many seconds before its actual expiry so we don't hand
# back a token that's about to die mid-call.
_EXPIRY_SKEW_SECONDS = 60


@dataclass
class _TokenState:
    """Per-client cached token state.

    ``expires_at`` is a ``time.monotonic()`` reading so wall-clock skew
    or NTP adjustments don't accidentally mark a fresh token as expired.
    """

    access_token: str
    refresh_token: str | None
    expires_at: float  # time.monotonic() based

    def is_expired(self) -> bool:
        """True if the token's expiry is within the skew window
        (treated as already expired so we don't hand back a token
        about to die mid-request).
        """
        return time.monotonic() >= self.expires_at


def _make_token_state(body: dict[str, Any]) -> _TokenState:
    """Build a ``_TokenState`` from a successful /ns-api/v2/tokens response.

    ``expires_in`` defaults to 3600s (NetSapiens default) if the upstream
    omits the field. ``refresh_token`` is optional — some token responses
    don't ship one, in which case future expiries skip the refresh step
    and go straight to a full password grant.
    """
    expires_in = int(body.get("expires_in") or 3600)
    return _TokenState(
        access_token=body["access_token"],
        refresh_token=body.get("refresh_token") or None,
        expires_at=time.monotonic() + expires_in - _EXPIRY_SKEW_SECONDS,
    )


def _normalize_base(base_url: str) -> str:
    """Reduce the stored base_url to scheme+origin (strip /ns-api/v2 suffix)."""
    parts = urlsplit(base_url.rstrip("/"))
    path = parts.path
    if path.endswith(NS_API_BASE):
        path = path[: -len(NS_API_BASE)]
    return urlunsplit((parts.scheme, parts.netloc, path.rstrip("/"), "", ""))


def _decrypt_secret_payload(credential: PlatformCredential) -> dict[str, str]:
    """Decrypt the credential's secret blob and parse the JSON payload."""
    enc = EncryptedCredential(
        encrypted_dek=credential.encrypted_dek,
        encrypted_payload=credential.encrypted_payload,
        iv=credential.iv,
        auth_tag=credential.auth_tag,
    )
    plaintext = decrypt_credential(enc)
    try:
        payload = json.loads(plaintext.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise NetSapiensAuthError(
            "Stored credential secret is not valid JSON",
            status_code=None,
        ) from exc
    finally:
        del plaintext
    if not isinstance(payload, dict):
        raise NetSapiensAuthError("Stored credential secret is not a JSON object")
    return payload


async def _exchange_password_grant(
    *,
    base_url: str,
    payload: dict[str, str],
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: httpx.Timeout | None = None,
) -> dict[str, Any]:
    """Fresh OAuth2 password-grant exchange.

    Returns the full parsed response body (caller passes it to
    ``_make_token_state`` to construct the cached state).
    """
    base = _normalize_base(base_url)
    token_url = f"{base}{NS_TOKEN_PATH}"
    required = ("client_id", "client_secret", "username", "password")
    for key in required:
        value = payload.get(key)
        if not isinstance(value, str) or not value:
            raise NetSapiensAuthError(f"Stored credential secret is missing required field '{key}'")

    client_timeout = timeout or httpx.Timeout(connect=5.0, read=30.0, write=5.0, pool=5.0)
    try:
        async with httpx.AsyncClient(transport=transport, timeout=client_timeout) as client:
            # /ns-api/v2/tokens uses application/json (httpx sets the
            # Content-Type automatically when json= is passed) rather
            # than the legacy /ns-api/oauth2/token form-encoded shape.
            resp = await client.post(
                token_url,
                json={
                    "grant_type": "password",
                    "client_id": payload["client_id"],
                    "client_secret": payload["client_secret"],
                    "username": payload["username"],
                    "password": payload["password"],
                },
                headers={"Accept": "application/json"},
            )
    except httpx.TimeoutException as exc:
        raise NetSapiensTimeout(
            f"Token exchange timed out talking to {base}{NS_TOKEN_PATH}"
        ) from exc

    if resp.status_code in (401, 403):
        raise NetSapiensAuthError(
            f"Token exchange returned {resp.status_code} — check credentials",
            status_code=resp.status_code,
        )
    if resp.status_code >= 500:
        # 5xx during token exchange is reasonable to surface as auth-error
        # to the caller — they can't do anything useful with a token they
        # couldn't obtain. ``status_code`` lets the router map to 502 if
        # it cares to distinguish.
        raise NetSapiensAuthError(
            f"Token endpoint returned {resp.status_code}",
            status_code=resp.status_code,
        )
    if not resp.is_success:
        raise NetSapiensAuthError(
            f"Token endpoint returned {resp.status_code}",
            status_code=resp.status_code,
        )

    try:
        body = resp.json()
    except json.JSONDecodeError as exc:
        raise NetSapiensInvalidResponse(
            "Token endpoint returned 2xx but the body was not JSON",
            status_code=resp.status_code,
        ) from exc

    access_token = (body.get("access_token") or "").strip()
    if not access_token:
        raise NetSapiensInvalidResponse(
            "Token endpoint returned 2xx but no access_token in the body",
            status_code=resp.status_code,
        )
    return body


async def _exchange_refresh_grant(
    *,
    base_url: str,
    payload: dict[str, str],
    refresh_token: str,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: httpx.Timeout | None = None,
) -> dict[str, Any]:
    """Refresh-grant exchange against ``/ns-api/v2/tokens`` (JSON body).

    Raises ``NetSapiensAuthError`` on 400/401 — caller should silently
    fall back to a full password grant. Raises on 5xx or timeout (the
    caller cannot meaningfully recover from those).
    """
    base = _normalize_base(base_url)
    token_url = f"{base}{NS_TOKEN_PATH}"
    client_timeout = timeout or httpx.Timeout(connect=5.0, read=30.0, write=5.0, pool=5.0)
    try:
        async with httpx.AsyncClient(transport=transport, timeout=client_timeout) as client:
            resp = await client.post(
                token_url,
                json={
                    "grant_type": "refresh_token",
                    "client_id": payload["client_id"],
                    "client_secret": payload["client_secret"],
                    "refresh_token": refresh_token,
                },
                headers={"Accept": "application/json"},
            )
    except httpx.TimeoutException as exc:
        raise NetSapiensAuthError(
            f"Refresh grant timed out talking to {base}{NS_TOKEN_PATH}"
        ) from exc

    if resp.status_code in (400, 401):
        raise NetSapiensAuthError(
            f"Refresh grant rejected ({resp.status_code}) — falling back",
            status_code=resp.status_code,
        )
    if not resp.is_success:
        raise NetSapiensAuthError(
            f"Refresh token endpoint returned {resp.status_code}",
            status_code=resp.status_code,
        )
    try:
        return resp.json()
    except json.JSONDecodeError as exc:
        raise NetSapiensAuthError(
            "Refresh token endpoint returned 2xx but body was not JSON"
        ) from exc


async def get_access_token(
    credential: PlatformCredential,
    token_state: _TokenState | None = None,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[str, _TokenState]:
    """Three-step token acquisition. Returns ``(access_token, new_state)``.

    1. Cached + not expired → return immediately (no network call).
    2. Cached + expired + refresh_token available → attempt refresh.
       - Success: return new state with updated tokens.
       - 400/401: fall through to step 3.
    3. Full password grant (always the fallback).

    Caller stores the returned ``_TokenState`` for the next call. Token
    state is in-memory only — process restart triggers step 3.
    """
    # Step 1: cached and valid
    if token_state is not None and not token_state.is_expired():
        return token_state.access_token, token_state

    payload = _decrypt_secret_payload(credential)
    try:
        # Step 2: attempt refresh if we have a refresh token
        if token_state is not None and token_state.refresh_token:
            try:
                body = await _exchange_refresh_grant(
                    base_url=credential.base_url,
                    payload=payload,
                    refresh_token=token_state.refresh_token,
                    transport=transport,
                )
                new_state = _make_token_state(body)
                return new_state.access_token, new_state
            except NetSapiensAuthError:
                # 400/401 (or any non-2xx refresh failure) silently falls
                # back to step 3. Server may have rotated the refresh
                # token or invalidated the session.
                pass

        # Step 3: full password grant
        body = await _exchange_password_grant(
            base_url=credential.base_url,
            payload=payload,
            transport=transport,
        )
    finally:
        # Drop the only Python reference to the plaintext secret bag.
        del payload

    new_state = _make_token_state(body)
    return new_state.access_token, new_state
