"""Minimal NetSapiens auth probe for Phase 1.4b credential validation.

Targets `GET /domains?limit=1` against the configured base_url to confirm that
the stored credentials successfully authenticate against the NetSapiens
platform. Two auth methods supported per `NETSAPIENS_API_SPEC.md` §1.1-1.2:

- `oauth2_password_grant`: POST /ns-api/oauth2/token (form-encoded), use the
  returned access_token as Bearer on the probe call.
- `api_key`: send the key directly as a Bearer on the probe call.

Phase 1.4b is intentionally minimal. Only the canonical `/ns-api/oauth2/token`
endpoint is attempted; the `/oauth2/token` fallback documented in §1.1 is
deferred to the Phase 2 engine HTTP client. A 404 from the canonical path
produces a clear, user-actionable error.

The probe never raises. Every failure mode is mapped to a `ProbeResult` with
`success=False`, a human-readable `error` string, and (when available) the
observed `http_status`. Total timeout budget is 10 seconds (or `timeout_s`).
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Literal

import httpx

AuthMethod = Literal["oauth2_password_grant", "api_key"]

_CANONICAL_API_PATH = "/ns-api/v2"
_CANONICAL_TOKEN_PATH = "/ns-api/oauth2/token"
_PROBE_PATH = "/ns-api/v2/domains"


@dataclass(frozen=True, slots=True)
class ProbeResult:
    """Outcome of one probe attempt. The probe itself never raises."""

    success: bool
    error: str | None
    latency_ms: int
    http_status: int | None


def _normalize_base(base_url: str) -> str:
    """Reduce the operator-supplied base_url to scheme+origin.

    Mirrors the normalization the old wrapper applied: strip trailing `/`,
    strip a trailing `/ns-api/v2` if present, strip any trailing `/` left
    over. Result is something like `https://portal.example.com` that the
    probe then appends canonical paths onto.
    """
    u = base_url.rstrip("/")
    if u.endswith(_CANONICAL_API_PATH):
        u = u[: -len(_CANONICAL_API_PATH)]
    return u.rstrip("/")


def _make_client(timeout_s: float) -> httpx.AsyncClient:
    """Construct the httpx client used for one probe.

    Lives behind a helper so tests can monkeypatch and swap in a
    `MockTransport` without touching the call sites.
    """
    return httpx.AsyncClient(timeout=httpx.Timeout(timeout_s))


def _parse_secret(secret_payload: bytes, auth_method: AuthMethod) -> tuple[dict | None, str | None]:
    """Decode the plaintext JSON payload and verify the keys for this method.

    Returns (payload_dict, None) on success, or (None, error_string) on failure.
    Error strings are surfaced verbatim via `last_validation_error`.
    """
    try:
        payload = json.loads(secret_payload.decode("utf-8"))
    except json.JSONDecodeError:
        return None, "Invalid secret payload: not valid JSON"
    except UnicodeDecodeError:
        return None, "Invalid secret payload: not valid UTF-8"

    if not isinstance(payload, dict):
        return None, "Invalid secret payload: not a JSON object"

    if auth_method == "oauth2_password_grant":
        required = ("client_id", "client_secret", "username", "password")
    elif auth_method == "api_key":
        required = ("api_key",)
    else:
        return None, f"Unknown auth_method: {auth_method!r}"

    for key in required:
        value = payload.get(key)
        if not isinstance(value, str) or not value:
            return None, f"Invalid secret payload: missing {key!r}"

    return payload, None


async def probe_credential(
    *,
    base_url: str,
    auth_method: AuthMethod,
    secret_payload: bytes,
    timeout_s: float = 10.0,
) -> ProbeResult:
    start = time.monotonic()

    def _elapsed_ms() -> int:
        return int((time.monotonic() - start) * 1000)

    payload, err = _parse_secret(secret_payload, auth_method)
    if err is not None:
        return ProbeResult(success=False, error=err, latency_ms=_elapsed_ms(), http_status=None)
    assert payload is not None  # narrow for the type checker

    base = _normalize_base(base_url)
    deadline = start + timeout_s

    async with _make_client(timeout_s) as client:
        if auth_method == "oauth2_password_grant":
            token_url = f"{base}{_CANONICAL_TOKEN_PATH}"
            try:
                token_resp = await client.post(
                    token_url,
                    data={
                        "grant_type": "password",
                        "client_id": payload["client_id"],
                        "client_secret": payload["client_secret"],
                        "username": payload["username"],
                        "password": payload["password"],
                    },
                    headers={"Accept": "application/json"},
                )
            except httpx.TimeoutException:
                return ProbeResult(
                    success=False,
                    error=f"Connection timeout after {timeout_s:.0f}s",
                    latency_ms=_elapsed_ms(),
                    http_status=None,
                )
            except httpx.ConnectError as exc:
                return ProbeResult(
                    success=False,
                    error=f"Cannot reach {base}: {str(exc)[:120]}",
                    latency_ms=_elapsed_ms(),
                    http_status=None,
                )
            except httpx.HTTPError as exc:
                return ProbeResult(
                    success=False,
                    error=f"HTTP transport error: {type(exc).__name__}",
                    latency_ms=_elapsed_ms(),
                    http_status=None,
                )

            if token_resp.status_code == 404:
                return ProbeResult(
                    success=False,
                    error=(
                        f"Token endpoint {_CANONICAL_TOKEN_PATH} returned 404 — verify "
                        "base_url and that this platform exposes OAuth2 at the canonical path"
                    ),
                    latency_ms=_elapsed_ms(),
                    http_status=404,
                )
            if token_resp.status_code == 401:
                return ProbeResult(
                    success=False,
                    error="401 Unauthorized — check credentials",
                    latency_ms=_elapsed_ms(),
                    http_status=401,
                )
            if token_resp.status_code == 403:
                return ProbeResult(
                    success=False,
                    error="403 Forbidden — credential lacks required scope",
                    latency_ms=_elapsed_ms(),
                    http_status=403,
                )
            if token_resp.status_code >= 500:
                return ProbeResult(
                    success=False,
                    error=(
                        f"NetSapiens returned {token_resp.status_code} "
                        f"{token_resp.reason_phrase} at token endpoint"
                    ),
                    latency_ms=_elapsed_ms(),
                    http_status=token_resp.status_code,
                )
            if not token_resp.is_success:
                return ProbeResult(
                    success=False,
                    error=f"Token endpoint returned {token_resp.status_code}",
                    latency_ms=_elapsed_ms(),
                    http_status=token_resp.status_code,
                )

            try:
                token_body = token_resp.json()
            except json.JSONDecodeError:
                return ProbeResult(
                    success=False,
                    error=(
                        f"Token endpoint returned {token_resp.status_code} but body was not JSON"
                    ),
                    latency_ms=_elapsed_ms(),
                    http_status=token_resp.status_code,
                )

            access_token = (token_body.get("access_token") or "").strip()
            if not access_token:
                return ProbeResult(
                    success=False,
                    error="Token endpoint returned 2xx but no access_token",
                    latency_ms=_elapsed_ms(),
                    http_status=token_resp.status_code,
                )
            bearer = access_token

        elif auth_method == "api_key":
            bearer = payload["api_key"].strip()
        else:
            return ProbeResult(
                success=False,
                error=f"Unknown auth_method: {auth_method!r}",
                latency_ms=_elapsed_ms(),
                http_status=None,
            )

        probe_url = f"{base}{_PROBE_PATH}"
        remaining = max(0.1, deadline - time.monotonic())
        try:
            probe_resp = await client.get(
                probe_url,
                params={"limit": "1"},
                headers={"Authorization": f"Bearer {bearer}"},
                timeout=httpx.Timeout(remaining),
            )
        except httpx.TimeoutException:
            return ProbeResult(
                success=False,
                error=f"Connection timeout after {timeout_s:.0f}s",
                latency_ms=_elapsed_ms(),
                http_status=None,
            )
        except httpx.ConnectError as exc:
            return ProbeResult(
                success=False,
                error=f"Cannot reach {base}: {str(exc)[:120]}",
                latency_ms=_elapsed_ms(),
                http_status=None,
            )
        except httpx.HTTPError as exc:
            return ProbeResult(
                success=False,
                error=f"HTTP transport error: {type(exc).__name__}",
                latency_ms=_elapsed_ms(),
                http_status=None,
            )

    if probe_resp.status_code == 401:
        return ProbeResult(
            success=False,
            error="401 Unauthorized — check credentials",
            latency_ms=_elapsed_ms(),
            http_status=401,
        )
    if probe_resp.status_code == 403:
        return ProbeResult(
            success=False,
            error="403 Forbidden — credential lacks required scope",
            latency_ms=_elapsed_ms(),
            http_status=403,
        )
    if probe_resp.status_code >= 500:
        return ProbeResult(
            success=False,
            error=f"NetSapiens returned {probe_resp.status_code} {probe_resp.reason_phrase}",
            latency_ms=_elapsed_ms(),
            http_status=probe_resp.status_code,
        )
    if not probe_resp.is_success:
        return ProbeResult(
            success=False,
            error=f"Probe returned {probe_resp.status_code}",
            latency_ms=_elapsed_ms(),
            http_status=probe_resp.status_code,
        )

    # Body-shape validation: a 2xx alone is not enough — a parked-domain
    # holding page returning 200 with a text/html body would otherwise pass.
    # The token-endpoint logic above does equivalent validation; we mirror
    # the discipline here. Per NETSAPIENS_API_SPEC § 6.1, GET /domains
    # returns a JSON array of domain records (empty list = valid auth with
    # no visible domains; non-list = something other than NetSapiens).
    ct_raw = probe_resp.headers.get("content-type", "")
    ct_media = ct_raw.split(";", 1)[0].strip().lower()
    if ct_media != "application/json":
        return ProbeResult(
            success=False,
            error=f"Probe returned unexpected content type: {ct_raw or '(missing)'}",
            latency_ms=_elapsed_ms(),
            http_status=probe_resp.status_code,
        )
    try:
        body = probe_resp.json()
    except json.JSONDecodeError:
        return ProbeResult(
            success=False,
            error="Probe returned 2xx but body was not JSON",
            latency_ms=_elapsed_ms(),
            http_status=probe_resp.status_code,
        )
    if not isinstance(body, list):
        return ProbeResult(
            success=False,
            error=(
                f"Probe returned 2xx but response was not a JSON array (got: {type(body).__name__})"
            ),
            latency_ms=_elapsed_ms(),
            http_status=probe_resp.status_code,
        )

    return ProbeResult(
        success=True,
        error=None,
        latency_ms=_elapsed_ms(),
        http_status=probe_resp.status_code,
    )
