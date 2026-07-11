"""Tests for NetSapiensClient — read-side gateway to NetSapiens v2."""

from __future__ import annotations

import json
from dataclasses import dataclass

import fakeredis.aioredis
import httpx
import pytest

from app.engine.netsapiens import auth as ns_auth
from app.engine.netsapiens.client import NetSapiensClient
from app.engine.netsapiens.errors import (
    NetSapiensAuthError,
    NetSapiensInvalidResponse,
    NetSapiensNotFound,
    NetSapiensRateLimit,
    NetSapiensServerError,
    NetSapiensTimeout,
)
from tests.netsapiens_test_helpers import (
    error_response,
    json_response,
    load_fixture,
    make_mock_transport,
)


@dataclass
class _FakeCredential:
    id: object = "00000000-0000-0000-0000-000000000001"
    base_url: str = "https://portal.example.com/ns-api/v2"
    auth_method: str = "oauth2_password_grant"
    encrypted_dek: bytes = b""
    encrypted_payload: bytes = b""
    iv: bytes = b""
    auth_tag: bytes = b""


_VALID_PAYLOAD = {
    "client_id": "cid",
    "client_secret": "csec",
    "username": "u",
    "password": "p",
}


@pytest.fixture
async def redis_client():
    r = fakeredis.aioredis.FakeRedis(decode_responses=True)
    try:
        yield r
    finally:
        await r.aclose()


def _patch_decrypt(monkeypatch: pytest.MonkeyPatch, payload: dict = _VALID_PAYLOAD) -> None:
    def fake_decrypt(_encrypted) -> bytes:
        return json.dumps(payload).encode("utf-8")

    monkeypatch.setattr(ns_auth, "decrypt_credential", fake_decrypt)


def _make_client_with_handler(
    redis,
    handler,
    *,
    cred_id: str = "00000000-0000-0000-0000-000000000001",
) -> tuple[NetSapiensClient, list[httpx.Request]]:
    transport, seen = make_mock_transport(handler)
    cred = _FakeCredential(id=cred_id)
    client = NetSapiensClient(cred, redis, transport=transport)
    return client, seen


# ----- get_domain -------------------------------------------------------------


async def test_get_domain_parses_fixture_into_pydantic_model(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)
    domain_body = load_fixture("domain_claude_com_mv.json")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == "/ns-api/v2/domains/claude.com.mv":
            assert req.headers["authorization"] == "Bearer tok"
            return json_response(domain_body)
        return error_response(500, message=f"unexpected {req.url.path}")

    client, _ = _make_client_with_handler(redis_client, handler)
    domain = await client.get_domain("claude.com.mv")

    # Kebab → snake-case mapping verification
    assert domain.domain == "claude.com.mv"
    assert domain.area_code == 412
    assert domain.caller_id_number == 4125551212
    assert domain.emergency_address_id == "a-6a065b9f6ff0d"
    assert domain.time_zone == "US/Eastern"
    assert domain.dial_policy == "US and Canada"
    assert domain.is_domain_locked == "no"
    assert domain.music_on_hold_enabled == "yes"
    # raw_response captured verbatim
    assert domain.raw["caller-id-name"] == 4125551212
    assert domain.raw["maxCallMinute"] == 0


async def test_get_domain_404_raises_not_found(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        return error_response(404, code=404, message="domain not found")

    client, _ = _make_client_with_handler(redis_client, handler)
    with pytest.raises(NetSapiensNotFound) as ei:
        await client.get_domain("missing.example.com")
    assert ei.value.status_code == 404
    assert ei.value.netsapiens_code == 404


async def test_get_domain_500_raises_server_error(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        return error_response(503, message="upstream down")

    client, _ = _make_client_with_handler(redis_client, handler)
    with pytest.raises(NetSapiensServerError) as ei:
        await client.get_domain("claude.com.mv")
    assert ei.value.status_code == 503


async def test_get_domain_429_raises_rate_limit(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        return error_response(429, message="too many requests")

    client, _ = _make_client_with_handler(redis_client, handler)
    with pytest.raises(NetSapiensRateLimit):
        await client.get_domain("claude.com.mv")


async def test_get_domain_2xx_non_json_raises_invalid_response(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        # Parked-domain holding page returns 200 with text/html
        return httpx.Response(
            200, text="<html>parked</html>", headers={"Content-Type": "text/html"}
        )

    client, _ = _make_client_with_handler(redis_client, handler)
    with pytest.raises(NetSapiensInvalidResponse):
        await client.get_domain("claude.com.mv")


async def test_get_domain_401_retry_with_fresh_token(monkeypatch, redis_client):
    """When the server returns 401 mid-request even on a not-yet-expired
    in-memory token (server-side rotation or revocation), the client
    clears self._token_state and retries once with a fresh password
    grant.

    Pre-populates self._token_state with a stale-but-not-expired token
    so the first /domains call goes out with "Bearer stale-tok"; the
    handler 401s; client drops state, retries get_access_token which
    issues a fresh password grant; second /domains call goes out with
    "Bearer fresh-tok" and succeeds.
    """
    import time

    from app.engine.netsapiens.auth import _TokenState

    _patch_decrypt(monkeypatch)

    call_count = {"token": 0, "domain": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            call_count["token"] += 1
            return json_response({"access_token": "fresh-tok", "expires_in": 3600})
        if req.url.path == "/ns-api/v2/domains/claude.com.mv":
            call_count["domain"] += 1
            auth = req.headers.get("authorization", "")
            if auth == "Bearer stale-tok":
                return error_response(401, code=401, message="token expired")
            assert auth == "Bearer fresh-tok"
            return json_response(load_fixture("domain_claude_com_mv.json"))
        return error_response(500)

    client, _ = _make_client_with_handler(redis_client, handler)
    # Pre-seed the per-instance state with a not-yet-expired stale token —
    # mirrors the server-side-rotation scenario: client thinks the token
    # is still good (1000s left on monotonic clock), server says 401.
    client._token_state = _TokenState(
        access_token="stale-tok",
        refresh_token=None,
        expires_at=time.monotonic() + 1000,
    )

    domain = await client.get_domain("claude.com.mv")

    assert domain.domain == "claude.com.mv"
    assert call_count["token"] == 1  # only the post-401 fresh password grant
    assert call_count["domain"] == 2  # stale 401, fresh 200


async def test_get_domain_persistent_401_raises_auth_error(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        return error_response(401, code=401, message="invalid token")

    client, _ = _make_client_with_handler(redis_client, handler)
    with pytest.raises(NetSapiensAuthError) as ei:
        await client.get_domain("claude.com.mv")
    assert ei.value.status_code == 401


async def test_get_domain_403_raises_auth_error(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        return error_response(403, code=403, message="forbidden")

    client, _ = _make_client_with_handler(redis_client, handler)
    with pytest.raises(NetSapiensAuthError) as ei:
        await client.get_domain("claude.com.mv")
    assert ei.value.status_code == 403


# ----- list_addresses ---------------------------------------------------------


async def test_list_addresses_parses_fixture(monkeypatch, redis_client):
    """Mock handler enforces the spec-contract pagination param. A
    regression that reintroduces start=1 returns [] — the off-by-one
    we lived through.
    """
    _patch_decrypt(monkeypatch)
    addresses = load_fixture("addresses_claude_com_mv.json")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/addresses":
            # Spec §3.2: start is 0-indexed. Mock simulates the off-by-one
            # bug: without start=0 the live API returns [].
            if req.url.params.get("start") != "0":
                return json_response([])
            return json_response(addresses)
        return error_response(500)

    client, _ = _make_client_with_handler(redis_client, handler)
    result = await client.list_addresses("claude.com.mv")

    assert len(result) == 1
    addr = result[0]
    assert addr.emergency_address_id == "a-6a065b9f6ff0d"
    assert addr.user == "*"
    assert addr.domain_default is True
    assert addr.address_name == "Claude"
    assert addr.address_line_1 == "280 Woodcreek Ln"
    assert addr.address_city == "Beaver"
    # PIDF-LO XML captured verbatim
    assert "presence xmlns" in addr.address_formatted_pidflo


async def test_list_addresses_query_string_matches_spec(monkeypatch, redis_client):
    """URL-contract test (banked Phase 2 discipline): the request the
    client constructs must carry the params the spec documents — and ONLY
    those params. For 2-i the spec-compliant call is start=0 + limit,
    with show_all_personal intentionally absent.

    Mock-vs-real divergence is invisible when handlers match by path
    only; this test asserts the actual query string.
    """
    _patch_decrypt(monkeypatch)

    captured_params: dict[str, str] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/addresses":
            captured_params.update(dict(req.url.params))
            return json_response([])
        return error_response(500)

    client, _ = _make_client_with_handler(redis_client, handler)
    await client.list_addresses("claude.com.mv")

    assert captured_params["start"] == "0", "start must be 0 (spec §3.2: 0-indexed)"
    assert captured_params["limit"] == "100"
    # show_all_personal=yes intentionally NOT passed in 2-i (gotcha #9 in spec).
    # Live verification found it returns mixed entity types (addresses +
    # address-endpoint bindings) that silently coerce via extra="allow"
    # into corrupt Address rows. Re-enabling requires a separate
    # preflight_address_endpoint table in Phase 2-iv.
    assert "show_all_personal" not in captured_params


async def test_list_addresses_envelope_shape_entity_named(monkeypatch, redis_client):
    """Spec §3.3 envelope shape: {"addresses": [...]} is accepted."""
    _patch_decrypt(monkeypatch)
    addresses = load_fixture("addresses_claude_com_mv.json")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        return json_response({"addresses": addresses})

    client, _ = _make_client_with_handler(redis_client, handler)
    result = await client.list_addresses("claude.com.mv")
    assert len(result) == 1
    assert result[0].address_name == "Claude"


async def test_list_addresses_envelope_shape_generic_data_wrapper(monkeypatch, redis_client):
    """Spec §3.3 envelope shape: {"data": [...]} is accepted."""
    _patch_decrypt(monkeypatch)
    addresses = load_fixture("addresses_claude_com_mv.json")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        return json_response({"data": addresses})

    client, _ = _make_client_with_handler(redis_client, handler)
    result = await client.list_addresses("claude.com.mv")
    assert len(result) == 1


async def test_list_addresses_unknown_envelope_raises_invalid_response(monkeypatch, redis_client):
    """Spec §3.3: an envelope we don't recognize raises NetSapiensInvalidResponse."""
    _patch_decrypt(monkeypatch)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        return json_response({"unexpected": "shape"})

    client, _ = _make_client_with_handler(redis_client, handler)
    with pytest.raises(NetSapiensInvalidResponse):
        await client.list_addresses("claude.com.mv")


async def test_list_addresses_empty_list(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        return json_response([])

    client, _ = _make_client_with_handler(redis_client, handler)
    result = await client.list_addresses("empty.example.com")
    assert result == []


async def test_list_addresses_auto_paginates(monkeypatch, redis_client):
    """When a page comes back full, the paginator asks for the next page.

    Per spec §3.2 the first page is start=0 (NOT start=1 — that off-by-one
    was the address-capture bug). Mock enforces start=0 on the first
    request and start=100 on the second.
    """
    _patch_decrypt(monkeypatch)

    one_addr = load_fixture("addresses_claude_com_mv.json")[0]
    page1 = [dict(one_addr, **{"emergency-address-id": f"a-{i}"}) for i in range(100)]
    page2 = [dict(one_addr, **{"emergency-address-id": "a-final"})]

    call_count = {"addresses": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/addresses":
            # Mock honors the spec contract: start=0 is first, start=100 is
            # second page. show_all_personal must NOT be passed in 2-i
            # (see test_list_addresses_query_string_matches_spec).
            assert "show_all_personal" not in req.url.params
            call_count["addresses"] += 1
            start = int(req.url.params.get("start", "-1"))
            if start == 0:
                return json_response(page1)
            if start == 100:
                return json_response(page2)
            return json_response([])  # any other start = misbehavior
        return error_response(500)

    client, _ = _make_client_with_handler(redis_client, handler)
    result = await client.list_addresses("claude.com.mv")

    assert len(result) == 101
    assert call_count["addresses"] == 2
    # Pagination correctly stops on the partial page
    assert result[-1].emergency_address_id == "a-final"


# ----- list_domains -----------------------------------------------------------


async def test_list_domains_parses_array(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)
    domain_body = load_fixture("domain_claude_com_mv.json")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == "/ns-api/v2/domains":
            assert req.url.params.get("start") == "0", "spec §3.2: 0-indexed"
            return json_response([domain_body])
        return error_response(500)

    client, _ = _make_client_with_handler(redis_client, handler)
    result = await client.list_domains(page_size=10)
    assert len(result) == 1
    assert result[0].domain == "claude.com.mv"


async def test_list_domains_envelope_shape_entity_named(monkeypatch, redis_client):
    """{"domains": [...]} envelope is accepted per spec §3.3."""
    _patch_decrypt(monkeypatch)
    domain_body = load_fixture("domain_claude_com_mv.json")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        return json_response({"domains": [domain_body]})

    client, _ = _make_client_with_handler(redis_client, handler)
    result = await client.list_domains()
    assert len(result) == 1
    assert result[0].domain == "claude.com.mv"


async def test_list_domains_non_array_raises_invalid_response(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        return json_response({"unexpected": "shape"})

    client, _ = _make_client_with_handler(redis_client, handler)
    with pytest.raises(NetSapiensInvalidResponse):
        await client.list_domains()


# ----- factory + timeout ------------------------------------------------------


async def test_client_timeout_raises_netsapiens_timeout(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        raise httpx.ReadTimeout("simulated timeout", request=req)

    client, _ = _make_client_with_handler(redis_client, handler)
    with pytest.raises(NetSapiensTimeout):
        await client.get_domain("claude.com.mv")


# ============================================================================
# Phase 2-iv.2 Category B — list_addresses_all_personal tests
# ============================================================================


async def test_list_addresses_all_personal_query_string_includes_show_all_personal(
    monkeypatch, redis_client
):
    """The new method must always pass ``show_all_personal=yes``. The
    legacy bare list_addresses() does NOT pass it. Verify the query
    string carries the flag verbatim across the wire.
    """
    _patch_decrypt(monkeypatch)
    seen_params: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == "/ns-api/v2/domains/abcrefrigeration.com/addresses":
            seen_params.append(dict(req.url.params))
            return json_response([])
        return error_response(500, message=f"unexpected {req.url.path}")

    client, _ = _make_client_with_handler(redis_client, handler)
    result = await client.list_addresses_all_personal("abcrefrigeration.com")

    assert result == []
    assert len(seen_params) == 1
    assert seen_params[0].get("show_all_personal") == "yes"


async def test_list_addresses_all_personal_paginates_with_extra_params(monkeypatch, redis_client):
    """The show_all_personal=yes flag must persist across all paginated
    requests, not just the first page. Force a 2-page walk and verify
    every request carries the flag.
    """
    _patch_decrypt(monkeypatch)
    # 100 = default _paginate page size. Return one full page + one short
    # page to trigger pagination termination.
    page_1 = [
        {
            "emergency-address-id": f"a-page1-{i:03d}",
            "domain": "abc",
            "user": "*",
        }
        for i in range(100)
    ]
    page_2 = [
        {
            "emergency-address-id": "a-page2-001",
            "domain": "abc",
            "user": "*",
        }
    ]
    seen_params: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == "/ns-api/v2/domains/abc/addresses":
            seen_params.append(dict(req.url.params))
            start = int(req.url.params.get("start", "0"))
            return json_response(page_1 if start == 0 else page_2)
        return error_response(500)

    client, _ = _make_client_with_handler(redis_client, handler)
    result = await client.list_addresses_all_personal("abc")

    assert len(result) == 101
    assert len(seen_params) == 2
    # show_all_personal=yes on BOTH pages
    assert all(p.get("show_all_personal") == "yes" for p in seen_params)


async def test_list_addresses_all_personal_envelope_handling(monkeypatch, redis_client):
    """Server may wrap the array in an ``addresses`` envelope. _paginate's
    expected_key="addresses" handles this; verify the parser correctly
    unwraps and validates each record.
    """
    _patch_decrypt(monkeypatch)
    body = {
        "addresses": [
            {
                "emergency-address-id": "a-envelope-1",
                "domain": "abc",
                "user": "*",
                "domain_default": True,
            },
            {
                "emergency-address-id": "a-envelope-2",
                "domain": "abc",
                "user": "221",
            },
        ]
    }

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == "/ns-api/v2/domains/abc/addresses":
            return json_response(body)
        return error_response(500)

    client, _ = _make_client_with_handler(redis_client, handler)
    result = await client.list_addresses_all_personal("abc")

    assert len(result) == 2
    assert result[0].emergency_address_id == "a-envelope-1"
    assert result[0].user == "*"
    assert result[1].emergency_address_id == "a-envelope-2"
    assert result[1].user == "221"


async def test_list_addresses_all_personal_empty_response(monkeypatch, redis_client):
    """Domain with zero captured addresses returns []. No errors, no
    exceptions — the parser tolerates the empty case cleanly.
    """
    _patch_decrypt(monkeypatch)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == "/ns-api/v2/domains/empty.test/addresses":
            return json_response([])
        return error_response(500)

    client, _ = _make_client_with_handler(redis_client, handler)
    result = await client.list_addresses_all_personal("empty.test")
    assert result == []


async def test_list_addresses_legacy_method_unchanged(monkeypatch, redis_client):
    """Regression guard: the legacy list_addresses() method does NOT
    pass show_all_personal — query string must be the bare start/limit
    set. Phase 2-iv.2 ships the new method alongside; the old one
    stays for diagnostic / Phase 2-i historical compatibility.
    """
    _patch_decrypt(monkeypatch)
    seen_params: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == "/ns-api/v2/domains/legacy.test/addresses":
            seen_params.append(dict(req.url.params))
            return json_response([])
        return error_response(500)

    client, _ = _make_client_with_handler(redis_client, handler)
    await client.list_addresses("legacy.test")

    assert len(seen_params) == 1
    # show_all_personal must NOT be present on the legacy method's query string.
    assert "show_all_personal" not in seen_params[0]


# ============================================================================
# Phase 2-iii.5 Step 3 / Category B — get_auto_attendant_detail client method
# ============================================================================


def test_url_construction_client():
    """Per Section 2 §2.3: auto_attendant_detail_path builds the
    canonical v45-spec endpoint URL with _q() encoding applied to each
    path segment. Tests the path helper in isolation (no HTTP).
    """
    from app.engine.netsapiens.paths import auto_attendant_detail_path

    url = auto_attendant_detail_path("abcrefrigeration.com", "2000", "Prompt_200001")
    assert url == (
        "/ns-api/v2/domains/abcrefrigeration.com/users/2000/autoattendants/Prompt_200001"
    )


async def test_returns_typed_model_client(monkeypatch, redis_client):
    """Per Section 2 §2.4: get_auto_attendant_detail returns an
    AutoAttendantDetail instance with fields parsed from the Q2-shape
    response body. Uses Step 2's abc fixture (probe Q2 verbatim) so
    parse + lift + filter all exercise the canonical wire shape.
    """
    from app.engine.netsapiens.models import AutoAttendantDetail

    _patch_decrypt(monkeypatch)
    body = load_fixture("auto_attendant_detail_abcref.json")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == (
            "/ns-api/v2/domains/abcrefrigeration.com/users/2000/autoattendants/Prompt_200001"
        ):
            return json_response(body)
        return error_response(500)

    client, _ = _make_client_with_handler(redis_client, handler)
    detail = await client.get_auto_attendant_detail("abcrefrigeration.com", "2000", "Prompt_200001")

    assert isinstance(detail, AutoAttendantDetail)
    assert detail.attendant_name == "Auto Attendant"
    assert detail.user == "2000"
    assert detail.starting_prompt == "Prompt_200001"
    # Lift + filter applied: 8 option keys made it through ^option-[0-9]+$
    assert len(detail.options) == 8
    # SIP sentinel survives polymorphic destination_user check
    assert detail.options["option-7"].destination_user == "[*]"


async def test_404_raises_not_found_client(monkeypatch, redis_client):
    """Per Section 3 §3.2: get_auto_attendant_detail's 404 → NetSapiensNotFound
    is the contract the _walk algorithm's AA_MENU_NODE_NOT_FOUND soft-stop
    path depends on (Section 1 D9 / R2-L7).
    """
    _patch_decrypt(monkeypatch)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        return error_response(404, code=404, message="not found")

    client, _ = _make_client_with_handler(redis_client, handler)
    with pytest.raises(NetSapiensNotFound) as ei:
        await client.get_auto_attendant_detail("abcrefrigeration.com", "2099", "Prompt_missing")
    assert ei.value.status_code == 404


# ----- api_key auth (Phase 4-MVP 2026-05-29) ----------------------------------


async def test_api_key_auth_sends_key_as_bearer_no_token_endpoint(monkeypatch, redis_client):
    """Phase 4-MVP: a credential with auth_method='api_key' sends the
    decrypted key as the Bearer directly — no /ns-api/v2/tokens hop.
    The probe already worked this way; the main client now matches."""
    _patch_decrypt(monkeypatch, payload={"api_key": "atlantech-API-key-PLACEHOLDER"})
    domain_body = load_fixture("domain_claude_com_mv.json")
    transport, seen = make_mock_transport(
        lambda req: (
            json_response(domain_body)
            if req.url.path == "/ns-api/v2/domains/claude.com.mv"
            else error_response(500, message=f"unexpected {req.url.path}")
        )
    )
    cred = _FakeCredential(auth_method="api_key")
    client = NetSapiensClient(cred, redis_client, transport=transport)
    domain = await client.get_domain("claude.com.mv")
    assert domain.domain == "claude.com.mv"

    # No call to /ns-api/v2/tokens — the api_key IS the bearer.
    assert not any(r.url.path == "/ns-api/v2/tokens" for r in seen)
    # The Bearer header carried the decrypted key verbatim.
    [domain_req] = [r for r in seen if r.url.path == "/ns-api/v2/domains/claude.com.mv"]
    assert domain_req.headers["authorization"] == "Bearer atlantech-API-key-PLACEHOLDER"


async def test_api_key_auth_does_not_retry_on_401(monkeypatch, redis_client):
    """OAuth credentials drop their cached token + retry once on 401
    (the upstream may have rotated the token). API keys have no token
    state to invalidate, so a 401 must raise immediately, NOT retry
    forever or silently spin. Caller's job to rotate the key."""
    _patch_decrypt(monkeypatch, payload={"api_key": "bad-key"})

    call_count = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        if req.url.path == "/ns-api/v2/tokens":
            raise AssertionError("api_key auth must NOT hit /ns-api/v2/tokens")
        return error_response(401, message="invalid api key")

    transport, _seen = make_mock_transport(handler)
    cred = _FakeCredential(auth_method="api_key")
    client = NetSapiensClient(cred, redis_client, transport=transport)
    with pytest.raises(NetSapiensAuthError) as ei:
        await client.get_domain("any.domain")
    assert ei.value.status_code == 401
    # Exactly one HTTP attempt — no retry-on-401 dance for api_key.
    assert call_count == 1


async def test_api_key_auth_raises_when_payload_missing_key(monkeypatch, redis_client):
    """A credential row marked auth_method=api_key but whose decrypted
    payload doesn't contain 'api_key' (or has an empty value) raises
    NetSapiensAuthError on first use — better than silently sending
    'Bearer ' with no token and getting a confusing 401."""
    _patch_decrypt(monkeypatch, payload={"wrong_field": "x"})
    transport, _ = make_mock_transport(lambda req: error_response(500))
    cred = _FakeCredential(auth_method="api_key")
    client = NetSapiensClient(cred, redis_client, transport=transport)
    with pytest.raises(NetSapiensAuthError, match="no usable 'api_key' value"):
        await client.get_domain("any.domain")
