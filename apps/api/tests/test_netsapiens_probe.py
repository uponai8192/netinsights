"""Unit tests for the NetSapiens auth probe primitive.

Uses httpx.MockTransport (built into httpx) to swap the transport for the
probe's internal client. No `respx` dep required.
"""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx
import pytest

from app.services import netsapiens_probe
from app.services.netsapiens_probe import probe_credential


def _install_mock_transport(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx.Request], httpx.Response],
) -> list[httpx.Request]:
    """Patch the probe's client factory to return a MockTransport client.

    Returns a list that the test can inspect to assert which URLs were called.
    """
    seen: list[httpx.Request] = []

    def wrapped(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return handler(req)

    def fake_make_client(timeout_s: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.MockTransport(wrapped),
            timeout=httpx.Timeout(timeout_s),
        )

    monkeypatch.setattr(netsapiens_probe, "_make_client", fake_make_client)
    return seen


def _oauth_secret() -> bytes:
    return json.dumps(
        {
            "client_id": "cid",
            "client_secret": "csec",
            "username": "u",
            "password": "p",
        }
    ).encode("utf-8")


def _api_key_secret() -> bytes:
    return json.dumps({"api_key": "key-xyz"}).encode("utf-8")


# ----- oauth2 path tests ------------------------------------------------------


async def test_oauth2_success(monkeypatch):
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/oauth2/token"):
            return httpx.Response(200, json={"access_token": "tok-abc", "expires_in": 3600})
        if req.url.path.endswith("/v2/domains"):
            return httpx.Response(200, json=[{"domain": "acme"}])
        return httpx.Response(500, text="unexpected")

    seen = _install_mock_transport(monkeypatch, handler)
    result = await probe_credential(
        base_url="https://portal.example.com",
        auth_method="oauth2_password_grant",
        secret_payload=_oauth_secret(),
    )

    assert result.success is True
    assert result.error is None
    assert result.http_status == 200
    assert result.latency_ms >= 0
    assert len(seen) == 2
    assert seen[1].headers["authorization"] == "Bearer tok-abc"


async def test_oauth2_token_401(monkeypatch):
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="bad creds")

    seen = _install_mock_transport(monkeypatch, handler)
    result = await probe_credential(
        base_url="https://portal.example.com",
        auth_method="oauth2_password_grant",
        secret_payload=_oauth_secret(),
    )

    assert result.success is False
    assert result.http_status == 401
    assert "Unauthorized" in result.error
    # Probe URL must not be reached after token failure.
    assert len(seen) == 1


async def test_oauth2_token_404_carries_canonical_path(monkeypatch):
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="not found")

    _install_mock_transport(monkeypatch, handler)
    result = await probe_credential(
        base_url="https://portal.example.com",
        auth_method="oauth2_password_grant",
        secret_payload=_oauth_secret(),
    )

    assert result.success is False
    assert result.http_status == 404
    assert "/ns-api/oauth2/token" in result.error
    assert "canonical path" in result.error


async def test_oauth2_probe_403(monkeypatch):
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/oauth2/token"):
            return httpx.Response(200, json={"access_token": "tok"})
        return httpx.Response(403, text="forbidden")

    _install_mock_transport(monkeypatch, handler)
    result = await probe_credential(
        base_url="https://portal.example.com",
        auth_method="oauth2_password_grant",
        secret_payload=_oauth_secret(),
    )

    assert result.success is False
    assert result.http_status == 403
    assert "Forbidden" in result.error


async def test_5xx_returns_specific_status(monkeypatch):
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/oauth2/token"):
            return httpx.Response(200, json={"access_token": "tok"})
        return httpx.Response(502, text="bad gateway")

    _install_mock_transport(monkeypatch, handler)
    result = await probe_credential(
        base_url="https://portal.example.com",
        auth_method="oauth2_password_grant",
        secret_payload=_oauth_secret(),
    )

    assert result.success is False
    assert result.http_status == 502
    assert "502" in result.error


async def test_timeout(monkeypatch):
    def handler(req: httpx.Request) -> httpx.Response:
        raise httpx.TimeoutException("simulated", request=req)

    _install_mock_transport(monkeypatch, handler)
    result = await probe_credential(
        base_url="https://portal.example.com",
        auth_method="oauth2_password_grant",
        secret_payload=_oauth_secret(),
        timeout_s=2.0,
    )

    assert result.success is False
    assert result.http_status is None
    assert "timeout" in result.error.lower()


async def test_connect_error(monkeypatch):
    def handler(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("nodename nor servname provided", request=req)

    _install_mock_transport(monkeypatch, handler)
    result = await probe_credential(
        base_url="https://nonexistent.example.com",
        auth_method="oauth2_password_grant",
        secret_payload=_oauth_secret(),
    )

    assert result.success is False
    assert result.http_status is None
    assert "Cannot reach" in result.error


async def test_token_2xx_without_access_token(monkeypatch):
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={})

    _install_mock_transport(monkeypatch, handler)
    result = await probe_credential(
        base_url="https://portal.example.com",
        auth_method="oauth2_password_grant",
        secret_payload=_oauth_secret(),
    )

    assert result.success is False
    assert "no access_token" in result.error


# ----- api_key path tests -----------------------------------------------------


async def test_api_key_success(monkeypatch):
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[])

    seen = _install_mock_transport(monkeypatch, handler)
    result = await probe_credential(
        base_url="https://portal.example.com",
        auth_method="api_key",
        secret_payload=_api_key_secret(),
    )

    assert result.success is True
    assert result.http_status == 200
    assert len(seen) == 1
    assert seen[0].headers["authorization"] == "Bearer key-xyz"


async def test_api_key_401(monkeypatch):
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(401)

    _install_mock_transport(monkeypatch, handler)
    result = await probe_credential(
        base_url="https://portal.example.com",
        auth_method="api_key",
        secret_payload=_api_key_secret(),
    )

    assert result.success is False
    assert result.http_status == 401


# ----- response-body shape tests ----------------------------------------------


async def test_probe_2xx_with_html_body_fails(monkeypatch):
    """Parked-domain holding pages return 200 with text/html — must NOT
    register as 'Validated'. This is the bug surfaced by the Phase 1.5
    smoke test against https://notreal.com/api/."""

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b"<html><body>Parked domain</body></html>",
            headers={"content-type": "text/html; charset=utf-8"},
        )

    _install_mock_transport(monkeypatch, handler)
    result = await probe_credential(
        base_url="https://notreal.example.com",
        auth_method="api_key",
        secret_payload=_api_key_secret(),
    )

    assert result.success is False
    assert result.http_status == 200
    assert "unexpected content type" in result.error
    assert "text/html" in result.error


async def test_probe_2xx_with_invalid_json_fails(monkeypatch):
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b"not json at all",
            headers={"content-type": "application/json"},
        )

    _install_mock_transport(monkeypatch, handler)
    result = await probe_credential(
        base_url="https://portal.example.com",
        auth_method="api_key",
        secret_payload=_api_key_secret(),
    )

    assert result.success is False
    assert result.http_status == 200
    assert "not JSON" in result.error


async def test_probe_2xx_with_non_array_json_fails(monkeypatch):
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"foo": "bar"})

    _install_mock_transport(monkeypatch, handler)
    result = await probe_credential(
        base_url="https://portal.example.com",
        auth_method="api_key",
        secret_payload=_api_key_secret(),
    )

    assert result.success is False
    assert result.http_status == 200
    assert "not a JSON array" in result.error
    assert "dict" in result.error


async def test_probe_2xx_with_empty_array_succeeds(monkeypatch):
    """Empty domains list is still a valid auth — the request reached
    NetSapiens and got back a well-formed (if empty) response."""

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[])

    _install_mock_transport(monkeypatch, handler)
    result = await probe_credential(
        base_url="https://portal.example.com",
        auth_method="api_key",
        secret_payload=_api_key_secret(),
    )

    assert result.success is True
    assert result.error is None
    assert result.http_status == 200


async def test_probe_2xx_with_populated_array_succeeds(monkeypatch):
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=[{"domain": "acme.example.com", "display_name": "Acme"}],
        )

    _install_mock_transport(monkeypatch, handler)
    result = await probe_credential(
        base_url="https://portal.example.com",
        auth_method="api_key",
        secret_payload=_api_key_secret(),
    )

    assert result.success is True
    assert result.http_status == 200


# ----- payload-shape tests ----------------------------------------------------


async def test_malformed_secret_payload_json(monkeypatch):
    _install_mock_transport(monkeypatch, lambda req: httpx.Response(200, json={}))
    result = await probe_credential(
        base_url="https://portal.example.com",
        auth_method="api_key",
        secret_payload=b"not json",
    )

    assert result.success is False
    assert "not valid JSON" in result.error
    assert result.http_status is None


async def test_oauth2_missing_required_key(monkeypatch):
    _install_mock_transport(monkeypatch, lambda req: httpx.Response(200, json={}))
    result = await probe_credential(
        base_url="https://portal.example.com",
        auth_method="oauth2_password_grant",
        secret_payload=json.dumps({"client_id": "x", "client_secret": "y"}).encode(),
    )

    assert result.success is False
    assert "missing 'username'" in result.error


async def test_api_key_missing_required_key(monkeypatch):
    _install_mock_transport(monkeypatch, lambda req: httpx.Response(200, json={}))
    result = await probe_credential(
        base_url="https://portal.example.com",
        auth_method="api_key",
        secret_payload=json.dumps({}).encode(),
    )

    assert result.success is False
    assert "missing 'api_key'" in result.error


# ----- normalization ----------------------------------------------------------


@pytest.mark.parametrize(
    "input_base",
    [
        "https://portal.example.com",
        "https://portal.example.com/",
        "https://portal.example.com/ns-api/v2",
        "https://portal.example.com/ns-api/v2/",
    ],
)
async def test_base_url_normalization(monkeypatch, input_base: str):
    captured_urls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        captured_urls.append(str(req.url))
        if req.url.path.endswith("/oauth2/token"):
            return httpx.Response(200, json={"access_token": "tok"})
        return httpx.Response(200, json=[])

    _install_mock_transport(monkeypatch, handler)
    await probe_credential(
        base_url=input_base,
        auth_method="oauth2_password_grant",
        secret_payload=_oauth_secret(),
    )

    # Both URLs must hit the canonical paths off the origin, regardless of how
    # the operator provided the base_url.
    assert any(u.endswith("/ns-api/oauth2/token") for u in captured_urls)
    assert any("/ns-api/v2/domains" in u for u in captured_urls)
    for u in captured_urls:
        assert u.startswith("https://portal.example.com/")
        assert "/ns-api/v2/ns-api/" not in u  # never double-prefixed


# ----- never-raises sanity ----------------------------------------------------


async def test_unknown_auth_method_returns_failure_result(monkeypatch):
    _install_mock_transport(monkeypatch, lambda req: httpx.Response(200, json={}))
    result = await probe_credential(
        base_url="https://portal.example.com",
        auth_method="unknown_method",  # type: ignore[arg-type]
        secret_payload=b"{}",
    )

    assert result.success is False
    assert "Unknown auth_method" in result.error


async def test_probe_never_raises_on_arbitrary_http_error(monkeypatch):
    """Even unusual HTTP errors map to a failure result, not an exception."""

    def handler(req: httpx.Request) -> httpx.Response:
        raise httpx.ReadError("read failed mid-stream", request=req)

    _install_mock_transport(monkeypatch, handler)
    result = await probe_credential(
        base_url="https://portal.example.com",
        auth_method="api_key",
        secret_payload=_api_key_secret(),
    )

    assert result.success is False
    assert "HTTP transport error" in result.error
