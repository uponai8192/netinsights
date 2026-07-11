"""Integration tests for the credentials router.

Probe is monkeypatched globally for the module — the default returns success,
individual tests override via the `set_probe` helper when they need failure
behavior.

The plaintext-leak canary at the bottom of this file is the
belt-and-suspenders check: response bodies, audit_log JSONB, AND captured
structlog output must not contain the literal secret needle string.
"""

from __future__ import annotations

import json
from uuid import UUID, uuid4

import pytest
import structlog
from sqlalchemy import select

from app.db.tenant_context import current_tenant_id_var
from app.models.audit_log import AuditLog
from app.services.kms_bootstrap import ensure_credential_kms_alias
from app.services.netsapiens_probe import ProbeResult
from tests.helpers import seed_tenant_user


@pytest.fixture(scope="session", autouse=True)
def _ensure_kms_alias() -> None:
    ensure_credential_kms_alias()


@pytest.fixture(autouse=True)
def _default_probe_ok(monkeypatch):
    async def stub(**_kwargs):
        return ProbeResult(success=True, error=None, latency_ms=33, http_status=200)

    monkeypatch.setattr("app.services.credentials.probe_credential", stub)


def set_probe(monkeypatch, result: ProbeResult) -> None:
    async def stub(**_kwargs):
        return result

    monkeypatch.setattr("app.services.credentials.probe_credential", stub)


# ----- seeding helpers --------------------------------------------------------
# Lifted to tests/helpers.py: seed_tenant_user.


def _create_body(*, label: str = "prod", secret: str = '{"api_key": "k"}') -> dict:
    return {
        "label": label,
        "role": "source",
        "base_url": "https://portal.example.com",
        "auth_method": "api_key",
        "secret_payload": secret,
    }


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


# ----- create -----------------------------------------------------------------


async def test_post_create_201_with_create_response_shape(client, make_jwt, db_session):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    resp = await client.post("/api/credentials", headers=_auth(token), json=_create_body())
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert "credential" in body and "probe" in body
    cred = body["credential"]
    for forbidden in (
        "encrypted_dek",
        "encrypted_payload",
        "iv",
        "auth_tag",
        "deleted_at",
        "secret_payload",
    ):
        assert forbidden not in cred
    assert cred["label"] == "prod"
    assert cred["last_validated_at"] is not None
    assert cred["last_validation_error"] is None
    assert body["probe"]["status"] == "ok"


async def test_post_create_probe_failure_still_returns_201(
    client, make_jwt, db_session, monkeypatch
):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    set_probe(
        monkeypatch,
        ProbeResult(
            success=False,
            error="401 Unauthorized — check credentials",
            latency_ms=5,
            http_status=401,
        ),
    )
    resp = await client.post("/api/credentials", headers=_auth(token), json=_create_body())
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["probe"]["status"] == "failed"
    assert body["probe"]["http_status"] == 401
    assert body["credential"]["last_validation_error"] == "401 Unauthorized — check credentials"
    assert body["credential"]["last_validated_at"] is None


# ----- schema-layer validation (422 cases) ------------------------------------


async def test_post_create_rejects_malformed_secret_payload_json(client, make_jwt, db_session):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    resp = await client.post(
        "/api/credentials",
        headers=_auth(token),
        json=_create_body(secret="not json at all"),
    )
    assert resp.status_code == 422
    assert "secret_payload" in resp.text


async def test_post_create_rejects_oauth2_missing_required_keys(client, make_jwt, db_session):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    body = _create_body()
    body["auth_method"] = "oauth2_password_grant"
    body["secret_payload"] = json.dumps({"client_id": "x", "client_secret": "y"})
    resp = await client.post("/api/credentials", headers=_auth(token), json=body)
    assert resp.status_code == 422


async def test_post_create_rejects_non_https_base_url(client, make_jwt, db_session):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    body = _create_body()
    body["base_url"] = "http://insecure.example.com"
    resp = await client.post("/api/credentials", headers=_auth(token), json=body)
    assert resp.status_code == 422


# ----- list, get --------------------------------------------------------------


async def test_get_list_returns_expected_shape(client, make_jwt, db_session):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    for i in range(2):
        await client.post(
            "/api/credentials", headers=_auth(token), json=_create_body(label=f"c{i}")
        )
    resp = await client.get("/api/credentials", headers=_auth(token))
    assert resp.status_code == 200
    items = resp.json()
    assert len(items) == 2
    for item in items:
        for forbidden in ("encrypted_dek", "encrypted_payload", "iv", "auth_tag", "deleted_at"):
            assert forbidden not in item


async def test_get_single_returns_expected_shape(client, make_jwt, db_session):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    created = (
        await client.post("/api/credentials", headers=_auth(token), json=_create_body())
    ).json()
    cid = created["credential"]["id"]
    resp = await client.get(f"/api/credentials/{cid}", headers=_auth(token))
    assert resp.status_code == 200
    item = resp.json()
    for forbidden in ("encrypted_dek", "encrypted_payload", "iv", "auth_tag", "deleted_at"):
        assert forbidden not in item


async def test_get_single_404_for_missing(client, make_jwt, db_session):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    resp = await client.get(f"/api/credentials/{uuid4()}", headers=_auth(token))
    assert resp.status_code == 404


async def test_get_single_404_after_delete(client, make_jwt, db_session):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    created = (
        await client.post("/api/credentials", headers=_auth(token), json=_create_body())
    ).json()
    cid = created["credential"]["id"]
    assert (await client.delete(f"/api/credentials/{cid}", headers=_auth(token))).status_code == 204
    resp = await client.get(f"/api/credentials/{cid}", headers=_auth(token))
    assert resp.status_code == 404


# ----- delete -----------------------------------------------------------------


async def test_delete_returns_204_then_get_404(client, make_jwt, db_session):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    created = (
        await client.post("/api/credentials", headers=_auth(token), json=_create_body())
    ).json()
    cid = created["credential"]["id"]
    assert (await client.delete(f"/api/credentials/{cid}", headers=_auth(token))).status_code == 204
    assert (await client.get(f"/api/credentials/{cid}", headers=_auth(token))).status_code == 404


async def test_delete_already_deleted_returns_404(client, make_jwt, db_session):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    created = (
        await client.post("/api/credentials", headers=_auth(token), json=_create_body())
    ).json()
    cid = created["credential"]["id"]
    assert (await client.delete(f"/api/credentials/{cid}", headers=_auth(token))).status_code == 204
    second = await client.delete(f"/api/credentials/{cid}", headers=_auth(token))
    assert second.status_code == 404


# ----- probe ------------------------------------------------------------------


async def test_probe_route_reruns_probe(client, make_jwt, db_session, monkeypatch):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    created = (
        await client.post("/api/credentials", headers=_auth(token), json=_create_body())
    ).json()
    cid = created["credential"]["id"]

    # Flip probe to failure for the re-probe call.
    set_probe(
        monkeypatch,
        ProbeResult(
            success=False,
            error="403 Forbidden — credential lacks required scope",
            latency_ms=8,
            http_status=403,
        ),
    )
    resp = await client.post(f"/api/credentials/{cid}/probe", headers=_auth(token))
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "failed"
    assert body["http_status"] == 403
    # last_validation_error updated on the credential row via subsequent GET.
    after = await client.get(f"/api/credentials/{cid}", headers=_auth(token))
    assert (
        after.json()["last_validation_error"] == "403 Forbidden — credential lacks required scope"
    )


async def test_probe_404_for_missing(client, make_jwt, db_session):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    resp = await client.post(f"/api/credentials/{uuid4()}/probe", headers=_auth(token))
    assert resp.status_code == 404


# ----- auth -------------------------------------------------------------------


@pytest.mark.parametrize(
    "method,path_template",
    [
        ("POST", "/api/credentials"),
        ("GET", "/api/credentials"),
        ("GET", "/api/credentials/{cid}"),
        ("DELETE", "/api/credentials/{cid}"),
        ("POST", "/api/credentials/{cid}/probe"),
    ],
)
async def test_all_routes_401_without_auth(client, method: str, path_template: str):
    path = path_template.format(cid=uuid4())
    if method == "POST" and path == "/api/credentials":
        resp = await client.request(method, path, json=_create_body())
    else:
        resp = await client.request(method, path)
    assert resp.status_code == 401, f"{method} {path} returned {resp.status_code}"


# ----- cross-tenant isolation -------------------------------------------------


async def test_cross_tenant_get_returns_404(client, make_jwt, db_session):
    _, _, token_a = await seed_tenant_user(db_session, make_jwt, slug=f"x-a-{uuid4().hex[:6]}")
    created = (
        await client.post("/api/credentials", headers=_auth(token_a), json=_create_body())
    ).json()
    cid = created["credential"]["id"]

    _, _, token_b = await seed_tenant_user(db_session, make_jwt, slug=f"x-b-{uuid4().hex[:6]}")
    resp = await client.get(f"/api/credentials/{cid}", headers=_auth(token_b))
    assert resp.status_code == 404


async def test_cross_tenant_list_returns_empty(client, make_jwt, db_session):
    _, _, token_a = await seed_tenant_user(db_session, make_jwt, slug=f"xl-a-{uuid4().hex[:6]}")
    await client.post("/api/credentials", headers=_auth(token_a), json=_create_body())

    _, _, token_b = await seed_tenant_user(db_session, make_jwt, slug=f"xl-b-{uuid4().hex[:6]}")
    resp = await client.get("/api/credentials", headers=_auth(token_b))
    assert resp.status_code == 200
    assert resp.json() == []


async def test_cross_tenant_delete_returns_404(client, make_jwt, db_session):
    _, _, token_a = await seed_tenant_user(db_session, make_jwt, slug=f"xd-a-{uuid4().hex[:6]}")
    created = (
        await client.post("/api/credentials", headers=_auth(token_a), json=_create_body())
    ).json()
    cid = created["credential"]["id"]

    _, _, token_b = await seed_tenant_user(db_session, make_jwt, slug=f"xd-b-{uuid4().hex[:6]}")
    resp = await client.delete(f"/api/credentials/{cid}", headers=_auth(token_b))
    assert resp.status_code == 404


async def test_cross_tenant_probe_returns_404(client, make_jwt, db_session):
    _, _, token_a = await seed_tenant_user(db_session, make_jwt, slug=f"xp-a-{uuid4().hex[:6]}")
    created = (
        await client.post("/api/credentials", headers=_auth(token_a), json=_create_body())
    ).json()
    cid = created["credential"]["id"]

    _, _, token_b = await seed_tenant_user(db_session, make_jwt, slug=f"xp-b-{uuid4().hex[:6]}")
    resp = await client.post(f"/api/credentials/{cid}/probe", headers=_auth(token_b))
    assert resp.status_code == 404


# ----- audit assertions -------------------------------------------------------


async def test_audit_row_present_after_create(client, make_jwt, db_session):
    tid, _, token = await seed_tenant_user(db_session, make_jwt)
    created = (
        await client.post("/api/credentials", headers=_auth(token), json=_create_body())
    ).json()
    cid = UUID(created["credential"]["id"])

    current_tenant_id_var.set(tid)
    rows = list(await db_session.scalars(select(AuditLog).where(AuditLog.target_id == cid)))
    actions = {r.action for r in rows}
    assert "credential.created" in actions
    assert "credential.probe_succeeded" in actions
    created_event = next(r for r in rows if r.action == "credential.created")
    for blob_key in ("encrypted_dek", "encrypted_payload", "iv", "auth_tag"):
        assert blob_key not in (created_event.after_value or {})


async def test_audit_rows_present_after_delete(client, make_jwt, db_session):
    tid, _, token = await seed_tenant_user(db_session, make_jwt)
    created = (
        await client.post("/api/credentials", headers=_auth(token), json=_create_body())
    ).json()
    cid = UUID(created["credential"]["id"])
    await client.delete(f"/api/credentials/{cid}", headers=_auth(token))

    current_tenant_id_var.set(tid)
    rows = list(await db_session.scalars(select(AuditLog).where(AuditLog.target_id == cid)))
    actions = {r.action for r in rows}
    assert {"credential.created", "credential.probe_succeeded", "credential.deleted"} <= actions
    deleted_event = next(r for r in rows if r.action == "credential.deleted")
    for blob_key in ("encrypted_dek", "encrypted_payload", "iv", "auth_tag"):
        assert blob_key not in (deleted_event.before_value or {})


async def test_audit_rows_present_after_reprobe(client, make_jwt, db_session):
    tid, _, token = await seed_tenant_user(db_session, make_jwt)
    created = (
        await client.post("/api/credentials", headers=_auth(token), json=_create_body())
    ).json()
    cid = UUID(created["credential"]["id"])
    await client.post(f"/api/credentials/{cid}/probe", headers=_auth(token))

    current_tenant_id_var.set(tid)
    rows = list(
        await db_session.scalars(
            select(AuditLog).where(
                AuditLog.target_id == cid,
                AuditLog.action == "credential.probe_succeeded",
            )
        )
    )
    # Two events: one from create, one from reprobe.
    assert len(rows) == 2


# ----- plaintext-leak canary --------------------------------------------------


async def test_no_plaintext_secret_in_any_response_audit_or_log(
    client, make_jwt, db_session, monkeypatch
):
    secret = "S3CRET-needle-payload-xyz-do-not-leak"
    tid, _, token = await seed_tenant_user(db_session, make_jwt, slug=f"canary-{uuid4().hex[:6]}")
    body = _create_body(secret=json.dumps({"api_key": secret}))

    captured: list[dict] = []
    with structlog.testing.capture_logs() as cap:
        # POST
        post_resp = await client.post("/api/credentials", headers=_auth(token), json=body)
        assert post_resp.status_code == 201
        cid = post_resp.json()["credential"]["id"]
        # GET list
        list_resp = await client.get("/api/credentials", headers=_auth(token))
        # GET single
        get_resp = await client.get(f"/api/credentials/{cid}", headers=_auth(token))
        # POST probe
        probe_resp = await client.post(f"/api/credentials/{cid}/probe", headers=_auth(token))
        # DELETE
        delete_resp = await client.delete(f"/api/credentials/{cid}", headers=_auth(token))
        captured = list(cap)

    # Every response body must not contain the needle.
    for resp in (post_resp, list_resp, get_resp, probe_resp, delete_resp):
        assert secret not in resp.text, f"secret leaked in response: {resp.url}"

    # Audit log rows must not contain the needle in any JSONB field.
    current_tenant_id_var.set(tid)
    audit_rows = list(
        await db_session.scalars(select(AuditLog).where(AuditLog.target_id == UUID(cid)))
    )
    for row in audit_rows:
        as_str = json.dumps(
            {
                "before": row.before_value,
                "after": row.after_value,
                "metadata": row.audit_metadata,
            }
        )
        assert secret not in as_str, f"secret leaked in audit_log action={row.action}"

    # Structlog captured events must not contain the needle.
    captured_str = json.dumps([dict(event) for event in captured], default=str)
    assert secret not in captured_str, "secret leaked in structlog output"
