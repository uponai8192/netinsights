"""Service-layer tests for tenant_settings.

The `tenants` table is not TenantMixin-scoped, so the listener does not
auto-filter; the service enforces tenant isolation explicitly via
`WHERE Tenant.id == current_tenant_id_var`. These tests verify that
discipline holds across get / update / cross-tenant access.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import select, text

from app.db.tenant_context import current_tenant_id_var
from app.models.audit_log import AuditLog
from app.services import tenant_settings as tenant_settings_service
from tests.helpers import seed_admin_user, seed_tenant


async def test_get_settings_returns_default_value(db_session):
    tid = await seed_tenant(db_session, slug=f"get-default-{uuid4().hex[:6]}")
    current_tenant_id_var.set(tid)
    snapshot = await tenant_settings_service.get_tenant_settings(db_session)
    assert snapshot.default_user_password == "Welcome1"


async def test_update_default_user_password_succeeds(db_session):
    tid = await seed_tenant(db_session, slug=f"upd-ok-{uuid4().hex[:6]}")
    actor = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)

    snapshot = await tenant_settings_service.update_tenant_settings(
        db_session,
        updates={"default_user_password": "NewPass2026"},
        actor_user_id=actor,
        actor_role="tenant_user",
        ip="127.0.0.1",
        user_agent="pytest",
    )
    assert snapshot.default_user_password == "NewPass2026"

    db_value = await db_session.execute(
        text("SELECT default_user_password FROM tenants WHERE id = :id"), {"id": tid}
    )
    assert db_value.scalar_one() == "NewPass2026"


async def test_update_unknown_field_raises_value_error(db_session):
    tid = await seed_tenant(db_session, slug=f"unknown-{uuid4().hex[:6]}")
    current_tenant_id_var.set(tid)
    with pytest.raises(ValueError, match="unknown settings"):
        await tenant_settings_service.update_tenant_settings(
            db_session,
            updates={"nonexistent_field": "v"},
            actor_user_id=uuid4(),
            actor_role="tenant_user",
            ip=None,
            user_agent=None,
        )


async def test_update_null_value_raises_value_error(db_session):
    tid = await seed_tenant(db_session, slug=f"null-{uuid4().hex[:6]}")
    current_tenant_id_var.set(tid)
    with pytest.raises(ValueError, match="cannot be set to null"):
        await tenant_settings_service.update_tenant_settings(
            db_session,
            updates={"default_user_password": None},
            actor_user_id=uuid4(),
            actor_role="tenant_user",
            ip=None,
            user_agent=None,
        )


async def test_update_empty_dict_is_noop_no_audit(db_session):
    tid = await seed_tenant(db_session, slug=f"empty-{uuid4().hex[:6]}")
    current_tenant_id_var.set(tid)

    await tenant_settings_service.update_tenant_settings(
        db_session,
        updates={},
        actor_user_id=uuid4(),
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )

    audit_rows = list(
        await db_session.scalars(
            select(AuditLog).where(AuditLog.action == "tenant_settings.updated")
        )
    )
    assert audit_rows == []


async def test_update_same_value_is_noop_no_audit(db_session):
    tid = await seed_tenant(
        db_session, slug=f"same-{uuid4().hex[:6]}", default_user_password="Welcome1"
    )
    current_tenant_id_var.set(tid)

    await tenant_settings_service.update_tenant_settings(
        db_session,
        updates={"default_user_password": "Welcome1"},
        actor_user_id=uuid4(),
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )

    audit_rows = list(
        await db_session.scalars(
            select(AuditLog).where(AuditLog.action == "tenant_settings.updated")
        )
    )
    assert audit_rows == []


async def test_update_writes_audit_row(db_session):
    tid = await seed_tenant(db_session, slug=f"audit-{uuid4().hex[:6]}")
    actor = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)

    await tenant_settings_service.update_tenant_settings(
        db_session,
        updates={"default_user_password": "NewPass2026"},
        actor_user_id=actor,
        actor_role="tenant_user",
        ip="10.0.0.1",
        user_agent="pytest",
    )

    audit_rows = list(
        await db_session.scalars(
            select(AuditLog).where(AuditLog.action == "tenant_settings.updated")
        )
    )
    assert len(audit_rows) == 1
    row = audit_rows[0]
    assert row.actor_user_id == actor
    assert row.actor_role == "tenant_user"
    assert row.tenant_id == tid
    assert row.target_type == "tenant_settings"
    assert row.target_id == tid
    # Phase 4-MVP added 6 fields; audit before/after snapshot uses the
    # full TenantSettingsSnapshot shape.
    assert row.before_value["default_user_password"] == "Welcome1"
    assert row.after_value["default_user_password"] == "NewPass2026"
    assert row.before_value["smtp_password_set"] is False
    assert row.after_value["smtp_password_set"] is False
    assert row.audit_metadata == {"changed_fields": ["default_user_password"]}


async def test_cross_tenant_isolation_get(db_session):
    tid_a = await seed_tenant(
        db_session, slug=f"iso-a-{uuid4().hex[:6]}", default_user_password="AValue"
    )
    tid_b = await seed_tenant(
        db_session, slug=f"iso-b-{uuid4().hex[:6]}", default_user_password="BValue"
    )

    current_tenant_id_var.set(tid_a)
    a = await tenant_settings_service.get_tenant_settings(db_session)
    assert a.default_user_password == "AValue"

    current_tenant_id_var.set(tid_b)
    b = await tenant_settings_service.get_tenant_settings(db_session)
    assert b.default_user_password == "BValue"


async def test_cross_tenant_isolation_update(db_session):
    tid_a = await seed_tenant(
        db_session, slug=f"iso-upd-a-{uuid4().hex[:6]}", default_user_password="AOriginal"
    )
    tid_b = await seed_tenant(db_session, slug=f"iso-upd-b-{uuid4().hex[:6]}")

    current_tenant_id_var.set(tid_b)
    await tenant_settings_service.update_tenant_settings(
        db_session,
        updates={"default_user_password": "BChanged"},
        actor_user_id=uuid4(),
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )

    a_value = await db_session.execute(
        text("SELECT default_user_password FROM tenants WHERE id = :id"),
        {"id": tid_a},
    )
    assert a_value.scalar_one() == "AOriginal"


async def test_service_raises_when_tenant_context_missing(db_session):
    # current_tenant_id_var defaults to None at the start of a fresh test.
    with pytest.raises(RuntimeError, match="without tenant context"):
        await tenant_settings_service.get_tenant_settings(db_session)


# Phase 4-MVP (2026-05-29): cloud_softphone_cid + per-tenant SMTP.


async def test_update_outbound_proxy_server_roundtrips(db_session):
    """Phase 4-MVP (migration 024): outbound_proxy_server is a plain
    text per-tenant override of platform_credentials.provisioning_
    core_server. Get + set round-trip; nullable."""
    tid = await seed_tenant(db_session, slug=f"oproxy-{uuid4().hex[:6]}")
    actor = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)
    snapshot = await tenant_settings_service.update_tenant_settings(
        db_session,
        updates={"outbound_proxy_server": "MyVoip-1"},
        actor_user_id=actor,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    assert snapshot.outbound_proxy_server == "MyVoip-1"
    snapshot = await tenant_settings_service.update_tenant_settings(
        db_session,
        updates={"outbound_proxy_server": None},
        actor_user_id=actor,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    assert snapshot.outbound_proxy_server is None


async def test_update_cloud_softphone_cid_roundtrips(db_session):
    tid = await seed_tenant(db_session, slug=f"cid-{uuid4().hex[:6]}")
    actor = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)
    snapshot = await tenant_settings_service.update_tenant_settings(
        db_session,
        updates={"cloud_softphone_cid": "MyVoip-1"},
        actor_user_id=actor,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    assert snapshot.cloud_softphone_cid == "MyVoip-1"

    # Clearing back to None is allowed (nullable column).
    snapshot = await tenant_settings_service.update_tenant_settings(
        db_session,
        updates={"cloud_softphone_cid": None},
        actor_user_id=actor,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    assert snapshot.cloud_softphone_cid is None


async def test_smtp_password_encrypts_and_decrypts(db_session):
    """The PATCH path encrypts plaintext via encrypt_credential into
    the 4 smtp_password_* columns; the migration-side helper
    get_tenant_smtp_password decrypts it back to plaintext."""
    tid = await seed_tenant(db_session, slug=f"smtp-{uuid4().hex[:6]}")
    actor = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)

    await tenant_settings_service.update_tenant_settings(
        db_session,
        updates={"smtp_password": "tenant-mailgun-secret-PLACEHOLDER"},
        actor_user_id=actor,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    snapshot = await tenant_settings_service.get_tenant_settings(db_session)
    assert snapshot.smtp_password_set is True
    # Snapshot does not expose the plaintext.
    assert not hasattr(snapshot, "smtp_password")

    plaintext = await tenant_settings_service.get_tenant_smtp_password(db_session)
    assert plaintext == "tenant-mailgun-secret-PLACEHOLDER"


async def test_smtp_password_empty_string_clears(db_session):
    tid = await seed_tenant(db_session, slug=f"smtp-clr-{uuid4().hex[:6]}")
    actor = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)

    await tenant_settings_service.update_tenant_settings(
        db_session,
        updates={"smtp_password": "first-value"},
        actor_user_id=actor,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    assert (await tenant_settings_service.get_tenant_smtp_password(db_session)) == "first-value"

    await tenant_settings_service.update_tenant_settings(
        db_session,
        updates={"smtp_password": ""},
        actor_user_id=actor,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    assert (await tenant_settings_service.get_tenant_smtp_password(db_session)) is None
    snapshot = await tenant_settings_service.get_tenant_settings(db_session)
    assert snapshot.smtp_password_set is False


async def test_get_tenant_smtp_password_returns_none_when_unset(db_session):
    tid = await seed_tenant(db_session, slug=f"smtp-none-{uuid4().hex[:6]}")
    current_tenant_id_var.set(tid)
    assert (await tenant_settings_service.get_tenant_smtp_password(db_session)) is None


async def test_audit_for_smtp_password_records_set_flag_not_plaintext(db_session):
    """The audit before/after must record smtp_password_set (the bool),
    NEVER the plaintext value. Defense-in-depth against a leaked DB
    backup of the audit_log table."""
    tid = await seed_tenant(db_session, slug=f"smtp-aud-{uuid4().hex[:6]}")
    actor = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)

    await tenant_settings_service.update_tenant_settings(
        db_session,
        updates={"smtp_password": "WOULD-BE-LEAKED-PLAINTEXT"},
        actor_user_id=actor,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    rows = list(
        await db_session.scalars(
            select(AuditLog).where(AuditLog.action == "tenant_settings.updated")
        )
    )
    assert len(rows) == 1
    row = rows[0]
    assert row.before_value["smtp_password_set"] is False
    assert row.after_value["smtp_password_set"] is True
    # The plaintext NEVER appears in either snapshot.
    for v in (row.before_value, row.after_value, row.audit_metadata):
        assert "WOULD-BE-LEAKED-PLAINTEXT" not in str(v)
    assert row.audit_metadata == {"changed_fields": ["smtp_password_set"]}
