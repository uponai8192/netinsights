"""Route tests for GET /api/source-domains."""

from __future__ import annotations

import json
from uuid import uuid4

import fakeredis.aioredis
import httpx
import pytest
from sqlalchemy import text

from app import cache as app_cache
from app.engine.netsapiens import auth as ns_auth
from app.engine.netsapiens import client as ns_client
from tests.helpers import seed_admin_user_with_jwt, seed_tenant_user
from tests.netsapiens_test_helpers import error_response, json_response

_VALID_SECRET_PAYLOAD = json.dumps(
    {"client_id": "cid", "client_secret": "csec", "username": "u", "password": "p"}
).encode("utf-8")


@pytest.fixture
async def fake_redis(monkeypatch):
    """Patch app.cache.get_redis to return a fakeredis client for this test."""
    r = fakeredis.aioredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr(app_cache, "get_redis", lambda: r)
    try:
        yield r
    finally:
        await r.aclose()


def _patch_netsapiens_transport(monkeypatch, handler) -> None:
    """Inject a MockTransport into the client + auth modules.

    Identical shape to ``tests/test_preflight_routes.py`` — the client
    + auth modules accept a transport kwarg but route code calls them
    without one. Patch both layers to substitute our captured
    MockTransport regardless of what the caller passes.
    """
    monkeypatch.setattr(ns_auth, "decrypt_credential", lambda _enc: _VALID_SECRET_PAYLOAD)
    transport_obj = httpx.MockTransport(handler)
    original_make = ns_client._make_client

    def patched_make(timeout, _transport=None):
        return original_make(timeout, transport_obj)

    monkeypatch.setattr(ns_client, "_make_client", patched_make)

    original_exchange = ns_auth._exchange_password_grant

    async def shimmed_exchange(*, base_url, payload, transport=None, timeout=None):
        return await original_exchange(
            base_url=base_url, payload=payload, transport=transport_obj, timeout=timeout
        )

    monkeypatch.setattr(ns_auth, "_exchange_password_grant", shimmed_exchange)


async def _seed_source_credential(db_session, tenant_id, user_id, *, role: str = "source"):
    """Insert a credential and commit (route tests need committed seed)."""
    cred_id = uuid4()
    await db_session.execute(
        text(
            """
            INSERT INTO platform_credentials
              (id, tenant_id, label, role, base_url, auth_method,
               encrypted_dek, encrypted_payload, iv, auth_tag,
               created_by_user_id)
            VALUES (:id, :tid, 'Source', :role,
                    'https://portal.example.com/ns-api/v2',
                    'oauth2_password_grant',
                    :blob, :blob, :iv, :tag, :uid)
            """
        ),
        {
            "id": cred_id,
            "tid": tenant_id,
            "role": role,
            "blob": b"x" * 16,
            "iv": b"x" * 12,
            "tag": b"x" * 16,
            "uid": user_id,
        },
    )
    await db_session.commit()
    return cred_id


# ----- happy path -------------------------------------------------------------


async def test_get_source_domains_returns_list(
    client, db_session, make_jwt, fake_redis, monkeypatch
):
    """Reseller-scoped credential enumerates every child domain it can see."""
    tid, uid, token = await seed_tenant_user(db_session, make_jwt)
    cred_id = await _seed_source_credential(db_session, tid, uid)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == "/ns-api/v2/domains":
            if req.url.params.get("start") != "0":
                return json_response([])
            return json_response(
                [
                    {
                        "domain": "abcrefrigeration.com",
                        "reseller": "AxtelConsulting",
                        "description": "ABC Refrigeration",
                        "domain-type": "Standard",
                    },
                    {
                        "domain": "claude.com.mv",
                        "reseller": "AxtelConsulting",
                        "description": "claude test",
                        "domain-type": "Standard",
                    },
                ]
            )
        return error_response(500)

    _patch_netsapiens_transport(monkeypatch, handler)

    resp = await client.get(
        f"/api/source-domains?credential_id={cred_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert isinstance(body, list)
    assert len(body) == 2
    by_domain = {row["domain"]: row for row in body}
    assert by_domain["abcrefrigeration.com"]["reseller"] == "AxtelConsulting"
    assert by_domain["abcrefrigeration.com"]["description"] == "ABC Refrigeration"
    assert by_domain["abcrefrigeration.com"]["domain_type"] == "Standard"
    assert by_domain["claude.com.mv"]["domain"] == "claude.com.mv"


async def test_get_source_domains_returns_empty_list(
    client, db_session, make_jwt, fake_redis, monkeypatch
):
    """A credential that sees no domains returns an empty array, 200 OK."""
    tid, uid, token = await seed_tenant_user(db_session, make_jwt)
    cred_id = await _seed_source_credential(db_session, tid, uid)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == "/ns-api/v2/domains":
            return json_response([])
        return error_response(500)

    _patch_netsapiens_transport(monkeypatch, handler)

    resp = await client.get(
        f"/api/source-domains?credential_id={cred_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    assert resp.json() == []


# ----- error normalization at the client boundary ---------------------------


async def test_get_source_domains_502_on_source_auth_failure(
    client, db_session, make_jwt, fake_redis, monkeypatch
):
    """Source platform 401 (even after token refresh) → 502 to the caller."""
    tid, uid, token = await seed_tenant_user(db_session, make_jwt)
    cred_id = await _seed_source_credential(db_session, tid, uid)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == "/ns-api/v2/domains":
            # Persistent 401 — the client retries once then raises
            # NetSapiensAuthError; the router maps to 502.
            return error_response(401, code=401, message="invalid_token")
        return error_response(500)

    _patch_netsapiens_transport(monkeypatch, handler)

    resp = await client.get(
        f"/api/source-domains?credential_id={cred_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 502
    assert "rejected the credential" in resp.json()["detail"]


async def test_get_source_domains_502_on_non_json_2xx(
    client, db_session, make_jwt, fake_redis, monkeypatch
):
    """A 200 with text/html (parked-domain holding page) → 502.

    The NetSapiens client rejects non-JSON 2xx (parked-domain
    discipline) via NetSapiensInvalidResponse; the router maps that
    to 502 with an explanatory detail.
    """
    tid, uid, token = await seed_tenant_user(db_session, make_jwt)
    cred_id = await _seed_source_credential(db_session, tid, uid)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == "/ns-api/v2/domains":
            # Park-page HTML body with text/html content-type.
            return httpx.Response(
                200,
                content=b"<html><body>This domain is parked</body></html>",
                headers={"Content-Type": "text/html; charset=utf-8"},
            )
        return error_response(500)

    _patch_netsapiens_transport(monkeypatch, handler)

    resp = await client.get(
        f"/api/source-domains?credential_id={cred_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 502
    assert "unexpected response" in resp.json()["detail"]


async def test_get_source_domains_502_on_source_server_error(
    client, db_session, make_jwt, fake_redis, monkeypatch
):
    """Source 500 surfaces as 502 (we treat upstream as a bad gateway)."""
    tid, uid, token = await seed_tenant_user(db_session, make_jwt)
    cred_id = await _seed_source_credential(db_session, tid, uid)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == "/ns-api/v2/domains":
            return error_response(500, code=500, message="upstream blew up")
        return error_response(500)

    _patch_netsapiens_transport(monkeypatch, handler)

    resp = await client.get(
        f"/api/source-domains?credential_id={cred_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 502


# ----- credential lookup / tenant isolation ----------------------------------


async def test_get_source_domains_404_when_credential_missing(
    client, db_session, make_jwt, fake_redis, monkeypatch
):
    """A made-up credential_id returns 404 — never reaches the source platform."""
    _tid, _uid, token = await seed_tenant_user(db_session, make_jwt)
    bogus_id = uuid4()

    def handler(req: httpx.Request) -> httpx.Response:
        # Should NEVER be called — credential lookup short-circuits.
        raise AssertionError(f"unexpected source call: {req.method} {req.url}")

    _patch_netsapiens_transport(monkeypatch, handler)

    resp = await client.get(
        f"/api/source-domains?credential_id={bogus_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 404
    assert "not found" in resp.json()["detail"].lower()


async def test_get_source_domains_404_when_credential_in_other_tenant(
    client, db_session, make_jwt, fake_redis, monkeypatch
):
    """A credential owned by another tenant is invisible (404, not 403)."""
    # Tenant A owns the credential.
    a_tid, a_uid, _a_token = await seed_tenant_user(db_session, make_jwt, slug="tenant-a")
    a_cred = await _seed_source_credential(db_session, a_tid, a_uid)
    # Tenant B tries to enumerate using A's credential id.
    _b_tid, _b_uid, b_token = await seed_tenant_user(db_session, make_jwt, slug="tenant-b")

    def handler(req: httpx.Request) -> httpx.Response:
        raise AssertionError(f"unexpected source call: {req.method} {req.url}")

    _patch_netsapiens_transport(monkeypatch, handler)

    resp = await client.get(
        f"/api/source-domains?credential_id={a_cred}",
        headers={"Authorization": f"Bearer {b_token}"},
    )
    assert resp.status_code == 404


# ----- validation + auth gates ----------------------------------------------


async def test_get_source_domains_422_when_credential_id_missing(
    client, db_session, make_jwt, fake_redis
):
    """No credential_id query param → FastAPI validation 422."""
    _tid, _uid, token = await seed_tenant_user(db_session, make_jwt)
    resp = await client.get(
        "/api/source-domains",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 422


async def test_get_source_domains_403_for_admin_role(client, db_session, make_jwt, fake_redis):
    """uponai_admin is NOT a tenant_user — gate rejects with 403."""
    _uid, token = await seed_admin_user_with_jwt(db_session, make_jwt)
    resp = await client.get(
        f"/api/source-domains?credential_id={uuid4()}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 403


# ----- POST /api/source-domains/capture-mapping (Phase 2-vi.2b) --------------
#
# Resolves or materializes a domain_mappings row from the source
# credential's default mapping rule. These tests don't touch the
# NetSapiens transport — capture-mapping is pure DB plumbing.


async def _set_default_mapping_via_service(
    db_session,
    *,
    tenant_id,
    user_id,
    credential_id,
    strategy: str = "keep",
    destination_postscript: str | None = None,
    destination_credential_id=None,
):
    """Helper: drive the credentials service to set a default rule, then
    commit so the route's session sees it. Mirrors the route's own
    behavior of commit-on-success."""
    from app.db.tenant_context import current_tenant_id_var
    from app.services import credentials as credentials_service

    current_tenant_id_var.set(tenant_id)
    await credentials_service.set_default_mapping(
        db_session,
        credential_id,
        destination_credential_id=destination_credential_id,
        same_domain_name=True,
        postscript_strategy=strategy,
        destination_postscript=destination_postscript,
        actor_user_id=user_id,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    await db_session.commit()


async def test_capture_mapping_creates_row_from_default(client, db_session, make_jwt):
    tid, uid, token = await seed_tenant_user(db_session, make_jwt)
    cred_id = await _seed_source_credential(db_session, tid, uid)
    await _set_default_mapping_via_service(
        db_session, tenant_id=tid, user_id=uid, credential_id=cred_id
    )

    resp = await client.post(
        "/api/source-domains/capture-mapping",
        headers={"Authorization": f"Bearer {token}"},
        json={"credential_id": str(cred_id), "source_domain": "abc.example.com"},
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["created"] is True
    assert body["source_domain"] == "abc.example.com"
    assert body["destination_domain"] == "abc.example.com"
    assert body["same_domain_name"] is True
    assert body["postscript_strategy"] == "keep"


async def test_capture_mapping_is_idempotent(client, db_session, make_jwt):
    tid, uid, token = await seed_tenant_user(db_session, make_jwt)
    cred_id = await _seed_source_credential(db_session, tid, uid)
    await _set_default_mapping_via_service(
        db_session, tenant_id=tid, user_id=uid, credential_id=cred_id
    )
    headers = {"Authorization": f"Bearer {token}"}
    payload = {"credential_id": str(cred_id), "source_domain": "abc.example.com"}

    first = await client.post("/api/source-domains/capture-mapping", headers=headers, json=payload)
    second = await client.post("/api/source-domains/capture-mapping", headers=headers, json=payload)

    assert first.status_code == 200 and second.status_code == 200
    assert first.json()["created"] is True
    assert second.json()["created"] is False
    assert first.json()["mapping_id"] == second.json()["mapping_id"]


async def test_capture_mapping_carries_override_postscript(client, db_session, make_jwt):
    tid, uid, token = await seed_tenant_user(db_session, make_jwt)
    cred_id = await _seed_source_credential(db_session, tid, uid)
    await _set_default_mapping_via_service(
        db_session,
        tenant_id=tid,
        user_id=uid,
        credential_id=cred_id,
        strategy="override",
        destination_postscript=".newportal",
    )

    resp = await client.post(
        "/api/source-domains/capture-mapping",
        headers={"Authorization": f"Bearer {token}"},
        json={"credential_id": str(cred_id), "source_domain": "abc.example.com"},
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["postscript_strategy"] == "override"
    assert body["destination_postscript"] == ".newportal"


async def test_capture_mapping_422_when_default_unset(client, db_session, make_jwt):
    """No default rule on the credential → 422 with a useful pointer."""
    tid, uid, token = await seed_tenant_user(db_session, make_jwt)
    cred_id = await _seed_source_credential(db_session, tid, uid)

    resp = await client.post(
        "/api/source-domains/capture-mapping",
        headers={"Authorization": f"Bearer {token}"},
        json={"credential_id": str(cred_id), "source_domain": "abc.example.com"},
    )

    assert resp.status_code == 422, resp.text
    assert "no default mapping rule configured" in resp.json()["detail"].lower()


async def test_capture_mapping_422_for_destination_credential(client, db_session, make_jwt):
    """Destination credentials don't have default rules — explicit error."""
    tid, uid, token = await seed_tenant_user(db_session, make_jwt)
    dest_cred = await _seed_source_credential(db_session, tid, uid, role="destination")

    resp = await client.post(
        "/api/source-domains/capture-mapping",
        headers={"Authorization": f"Bearer {token}"},
        json={"credential_id": str(dest_cred), "source_domain": "abc.example.com"},
    )

    assert resp.status_code == 422, resp.text
    assert "source credentials" in resp.json()["detail"].lower()


async def test_capture_mapping_422_for_missing_credential(client, db_session, make_jwt):
    """Credential ID not in this tenant (or doesn't exist anywhere) → 422."""
    _tid, _uid, token = await seed_tenant_user(db_session, make_jwt)
    resp = await client.post(
        "/api/source-domains/capture-mapping",
        headers={"Authorization": f"Bearer {token}"},
        json={"credential_id": str(uuid4()), "source_domain": "abc.example.com"},
    )
    assert resp.status_code == 422


async def test_capture_mapping_heals_legacy_row_with_null_source_credential(
    client, db_session, make_jwt
):
    """Legacy domain_mappings rows created via the pre-2-i Configure form
    have source_credential_id=NULL, which preflight rejects with a 400.
    capture-mapping must heal these rows by setting source_credential_id
    to the calling credential — the operator's click IS the assertion
    of which credential owns the domain. Without the heal, every legacy
    row in the user's 602-domain set requires a manual edit. Bug
    surfaced live on myvoip.mv after Phase 2-vi.3 ship."""
    tid, uid, token = await seed_tenant_user(db_session, make_jwt)
    cred_id = await _seed_source_credential(db_session, tid, uid)
    await _set_default_mapping_via_service(
        db_session, tenant_id=tid, user_id=uid, credential_id=cred_id
    )
    # Legacy row: source_credential_id deliberately NULL, mimicking what
    # the pre-2-i Configure form created.
    legacy_id = uuid4()
    await db_session.execute(
        text(
            """
            INSERT INTO domain_mappings
              (id, tenant_id, source_domain, destination_domain,
               same_domain_name, postscript_strategy,
               source_credential_id, created_by_user_id)
            VALUES (:id, :tid, 'myvoip.mv', 'myvoip.mv',
                    true, 'keep',
                    NULL, :uid)
            """
        ),
        {"id": legacy_id, "tid": tid, "uid": uid},
    )
    await db_session.commit()

    resp = await client.post(
        "/api/source-domains/capture-mapping",
        headers={"Authorization": f"Bearer {token}"},
        json={"credential_id": str(cred_id), "source_domain": "myvoip.mv"},
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["mapping_id"] == str(legacy_id)
    assert body["created"] is False
    # Verify the heal landed on the DB row, not just the response.
    from sqlalchemy import select as sa_select

    from app.db.tenant_context import current_tenant_id_var
    from app.models.domain_mapping import DomainMapping

    current_tenant_id_var.set(tid)
    row = await db_session.scalar(sa_select(DomainMapping).where(DomainMapping.id == legacy_id))
    assert row is not None
    assert row.source_credential_id == cred_id


async def test_capture_mapping_reuses_existing_explicit_mapping(client, db_session, make_jwt):
    """If an operator-created (non-default) mapping for this source_domain
    already exists, capture-mapping returns it untouched (created=False)
    even when the default rule diverges. The explicit row wins."""
    tid, uid, token = await seed_tenant_user(db_session, make_jwt)
    cred_id = await _seed_source_credential(db_session, tid, uid)
    # Default says "keep" postscript, no destination_postscript.
    await _set_default_mapping_via_service(
        db_session, tenant_id=tid, user_id=uid, credential_id=cred_id
    )
    # Operator-created mapping with override strategy already in place.
    explicit_id = uuid4()
    await db_session.execute(
        text(
            """
            INSERT INTO domain_mappings
              (id, tenant_id, source_domain, destination_domain,
               same_domain_name, postscript_strategy, destination_postscript,
               source_credential_id, created_by_user_id)
            VALUES (:id, :tid, 'abc.example.com', 'abc.example.com',
                    true, 'override', '.handpicked',
                    :sc, :uid)
            """
        ),
        {"id": explicit_id, "tid": tid, "sc": cred_id, "uid": uid},
    )
    await db_session.commit()

    resp = await client.post(
        "/api/source-domains/capture-mapping",
        headers={"Authorization": f"Bearer {token}"},
        json={"credential_id": str(cred_id), "source_domain": "abc.example.com"},
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["created"] is False
    assert body["mapping_id"] == str(explicit_id)
    assert body["postscript_strategy"] == "override"
    assert body["destination_postscript"] == ".handpicked"
