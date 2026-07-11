"""Integration tests for the tenant settings router."""

from __future__ import annotations

from uuid import uuid4

from sqlalchemy import select, text

from app.db.tenant_context import current_tenant_id_var
from app.models.audit_log import AuditLog
from tests.helpers import seed_admin_user_with_jwt, seed_tenant_user


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _defaults(**overrides: object) -> dict:
    """Expected response body when no per-tenant settings are configured.

    The default_user_password defaults to "Welcome1" (migration 007);
    every Phase 4 field (cloud_softphone_cid + SMTP) defaults to None /
    False. Overrides let individual tests assert specific changes
    without restating all 7 keys.
    """
    base: dict = {
        "default_user_password": "Welcome1",
        "cloud_softphone_cid": None,
        "outbound_proxy_server": None,
        "smtp_from_address": None,
        "smtp_hostname": None,
        "smtp_port": None,
        "smtp_username": None,
        "smtp_password_set": False,
    }
    base.update(overrides)
    return base


# ----- GET --------------------------------------------------------------------


async def test_get_settings_returns_200_with_default(client, make_jwt, db_session):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    resp = await client.get("/api/tenant/settings", headers=_auth(token))
    assert resp.status_code == 200, resp.text
    assert resp.json() == _defaults()


async def test_get_settings_401_without_auth(client):
    resp = await client.get("/api/tenant/settings")
    assert resp.status_code == 401


async def test_get_settings_403_for_uponai_admin(client, make_jwt, db_session):
    _, token = await seed_admin_user_with_jwt(db_session, make_jwt)
    resp = await client.get("/api/tenant/settings", headers=_auth(token))
    assert resp.status_code == 403


# ----- PATCH ------------------------------------------------------------------


async def test_patch_settings_updates_password(client, make_jwt, db_session):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    resp = await client.patch(
        "/api/tenant/settings",
        headers=_auth(token),
        json={"default_user_password": "NewPass2026"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json() == _defaults(default_user_password="NewPass2026")

    # Follow-up GET reflects the change.
    get_resp = await client.get("/api/tenant/settings", headers=_auth(token))
    assert get_resp.json() == _defaults(default_user_password="NewPass2026")


async def test_patch_settings_empty_body_is_noop(client, make_jwt, db_session):
    tid, _, token = await seed_tenant_user(db_session, make_jwt)
    resp = await client.patch("/api/tenant/settings", headers=_auth(token), json={})
    assert resp.status_code == 200
    assert resp.json() == _defaults()

    current_tenant_id_var.set(tid)
    rows = list(
        await db_session.scalars(
            select(AuditLog).where(AuditLog.action == "tenant_settings.updated")
        )
    )
    assert rows == []


async def test_patch_settings_rejects_unknown_field_422(client, make_jwt, db_session):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    resp = await client.patch("/api/tenant/settings", headers=_auth(token), json={"foo": "bar"})
    assert resp.status_code == 422


async def test_patch_settings_rejects_wrong_type_422(client, make_jwt, db_session):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    resp = await client.patch(
        "/api/tenant/settings",
        headers=_auth(token),
        json={"default_user_password": 12345},
    )
    assert resp.status_code == 422


async def test_patch_settings_rejects_explicit_null_422(client, make_jwt, db_session):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    resp = await client.patch(
        "/api/tenant/settings",
        headers=_auth(token),
        json={"default_user_password": None},
    )
    assert resp.status_code == 422
    assert "null" in resp.text


async def test_patch_settings_401_without_auth(client):
    resp = await client.patch("/api/tenant/settings", json={"default_user_password": "x"})
    assert resp.status_code == 401


async def test_patch_settings_403_for_uponai_admin(client, make_jwt, db_session):
    _, token = await seed_admin_user_with_jwt(db_session, make_jwt)
    resp = await client.patch(
        "/api/tenant/settings",
        headers=_auth(token),
        json={"default_user_password": "x"},
    )
    assert resp.status_code == 403


# ----- cross-tenant isolation -------------------------------------------------


async def test_cross_tenant_isolation_get(client, make_jwt, db_session):
    _, _, token_a = await seed_tenant_user(db_session, make_jwt, slug=f"iso-a-{uuid4().hex[:6]}")
    await client.patch(
        "/api/tenant/settings",
        headers=_auth(token_a),
        json={"default_user_password": "AValue"},
    )
    _, _, token_b = await seed_tenant_user(db_session, make_jwt, slug=f"iso-b-{uuid4().hex[:6]}")
    resp = await client.get("/api/tenant/settings", headers=_auth(token_b))
    assert resp.json() == _defaults()


async def test_cross_tenant_isolation_patch(client, make_jwt, db_session):
    tid_a, _, _ = await seed_tenant_user(db_session, make_jwt, slug=f"piso-a-{uuid4().hex[:6]}")
    _, _, token_b = await seed_tenant_user(db_session, make_jwt, slug=f"piso-b-{uuid4().hex[:6]}")
    await client.patch(
        "/api/tenant/settings",
        headers=_auth(token_b),
        json={"default_user_password": "BChanged"},
    )
    a_value = await db_session.execute(
        text("SELECT default_user_password FROM tenants WHERE id = :id"),
        {"id": tid_a},
    )
    assert a_value.scalar_one() == "Welcome1"


# ----- audit row assertions ---------------------------------------------------


async def test_audit_row_present_after_patch(client, make_jwt, db_session):
    tid, uid, token = await seed_tenant_user(db_session, make_jwt)
    await client.patch(
        "/api/tenant/settings",
        headers=_auth(token),
        json={"default_user_password": "NewPass2026"},
    )

    current_tenant_id_var.set(tid)
    rows = list(
        await db_session.scalars(
            select(AuditLog).where(AuditLog.action == "tenant_settings.updated")
        )
    )
    assert len(rows) == 1
    row = rows[0]
    assert row.actor_user_id == uid
    assert row.actor_role == "tenant_user"
    assert row.tenant_id == tid
    assert row.target_type == "tenant_settings"
    assert row.before_value == _defaults()
    assert row.after_value == _defaults(default_user_password="NewPass2026")
    assert row.audit_metadata == {"changed_fields": ["default_user_password"]}


async def test_patch_settings_cloud_softphone_cid_roundtrips(client, make_jwt, db_session):
    """Phase 4-MVP: cloud_softphone_cid is a plain display field."""
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    resp = await client.patch(
        "/api/tenant/settings",
        headers=_auth(token),
        json={"cloud_softphone_cid": "MyVoip-1"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json() == _defaults(cloud_softphone_cid="MyVoip-1")

    get_resp = await client.get("/api/tenant/settings", headers=_auth(token))
    assert get_resp.json()["cloud_softphone_cid"] == "MyVoip-1"


async def test_patch_settings_smtp_fields_roundtrip_without_password(client, make_jwt, db_session):
    """Phase 4-MVP: the 4 non-secret SMTP fields round-trip as plain
    strings; smtp_password_set remains False until smtp_password is set."""
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    resp = await client.patch(
        "/api/tenant/settings",
        headers=_auth(token),
        json={
            "smtp_from_address": "no_reply@tenant-x.example.com",
            "smtp_hostname": "ssl://smtp.mailgun.org",
            "smtp_port": "465",
            "smtp_username": "no_reply@tenant-x.example.com",
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json() == _defaults(
        smtp_from_address="no_reply@tenant-x.example.com",
        smtp_hostname="ssl://smtp.mailgun.org",
        smtp_port="465",
        smtp_username="no_reply@tenant-x.example.com",
    )


async def test_patch_settings_smtp_password_encrypts_and_sets_flag(client, make_jwt, db_session):
    """Phase 4-MVP: PATCHing smtp_password stores it encrypted; GET
    NEVER returns the plaintext, only smtp_password_set=True."""
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    resp = await client.patch(
        "/api/tenant/settings",
        headers=_auth(token),
        json={"smtp_password": "tenant-mailgun-key-PLACEHOLDER"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["smtp_password_set"] is True
    # The PATCH response is the snapshot, NOT the plaintext.
    assert "smtp_password" not in body
    assert "tenant-mailgun-key-PLACEHOLDER" not in resp.text

    # Subsequent GET also never leaks the plaintext.
    get_resp = await client.get("/api/tenant/settings", headers=_auth(token))
    assert get_resp.json()["smtp_password_set"] is True
    assert "smtp_password" not in get_resp.json()
    assert "tenant-mailgun-key-PLACEHOLDER" not in get_resp.text


async def test_patch_settings_smtp_password_empty_string_clears_it(client, make_jwt, db_session):
    """Sending smtp_password='' clears the four encrypted columns
    back to NULL — the documented way to unset the field."""
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    # First set it.
    await client.patch(
        "/api/tenant/settings",
        headers=_auth(token),
        json={"smtp_password": "first-value"},
    )
    # Then clear with empty string.
    resp = await client.patch(
        "/api/tenant/settings",
        headers=_auth(token),
        json={"smtp_password": ""},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["smtp_password_set"] is False


async def test_no_audit_row_for_noop_patch(client, make_jwt, db_session):
    tid, _, token = await seed_tenant_user(db_session, make_jwt)
    # Patch with the same value already in the DB.
    await client.patch(
        "/api/tenant/settings",
        headers=_auth(token),
        json={"default_user_password": "Welcome1"},
    )
    current_tenant_id_var.set(tid)
    rows = list(
        await db_session.scalars(
            select(AuditLog).where(AuditLog.action == "tenant_settings.updated")
        )
    )
    assert rows == []
