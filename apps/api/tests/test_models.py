"""Model-level smoke tests: each table can be inserted, queried, soft-deleted,
and rejects bad data via DB constraints."""

from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app.db.tenant_context import current_tenant_id_var
from app.models import (
    AuditLog,
    DomainMapping,
    Invitation,
    PlatformCredential,
    Tenant,
    User,
)


async def _seed_tenant(db_session, slug: str = "acme") -> Tenant:
    tenant = Tenant(name="Acme", slug=slug)
    db_session.add(tenant)
    await db_session.flush()
    current_tenant_id_var.set(tenant.id)
    return tenant


async def _seed_admin_user(db_session, email: str = "admin@uponai.com") -> User:
    user = User(
        external_id=f"auth0|{uuid4()}",
        email=email,
        name="Admin",
        role="uponai_admin",
        tenant_id=None,
    )
    db_session.add(user)
    await db_session.flush()
    return user


async def test_tenant_crud(db_session):
    tenant = Tenant(name="Acme Telecom", slug="acme-telecom")
    db_session.add(tenant)
    await db_session.flush()

    current_tenant_id_var.set(tenant.id)
    found = (await db_session.execute(select(Tenant).where(Tenant.id == tenant.id))).scalar_one()
    assert found.slug == "acme-telecom"
    assert found.status == "active"
    assert found.plan == "standard"
    assert found.created_at is not None
    assert found.deleted_at is None


async def test_tenant_slug_unique(db_session):
    db_session.add(Tenant(name="A", slug="dup"))
    await db_session.flush()
    db_session.add(Tenant(name="B", slug="dup"))
    with pytest.raises(IntegrityError):
        await db_session.flush()


async def test_user_role_tenant_consistency_admin_requires_null(db_session):
    tenant = await _seed_tenant(db_session)
    bad = User(
        external_id=f"auth0|{uuid4()}",
        email="bad-admin@uponai.com",
        name="Bad",
        role="uponai_admin",
        tenant_id=tenant.id,
    )
    db_session.add(bad)
    with pytest.raises(IntegrityError):
        await db_session.flush()


async def test_user_role_tenant_consistency_tenant_requires_id(db_session):
    bad = User(
        external_id=f"auth0|{uuid4()}",
        email="bad-user@example.com",
        name="Bad",
        role="tenant_user",
        tenant_id=None,
    )
    db_session.add(bad)
    with pytest.raises(IntegrityError):
        await db_session.flush()


async def test_user_email_case_insensitive_unique(db_session):
    await _seed_admin_user(db_session, email="user@example.com")
    dup = User(
        external_id=f"auth0|{uuid4()}",
        email="USER@example.com",
        name="Dup",
        role="uponai_admin",
        tenant_id=None,
    )
    db_session.add(dup)
    with pytest.raises(IntegrityError):
        await db_session.flush()


async def test_invitation_default_expires_in_seven_days(db_session):
    admin = await _seed_admin_user(db_session)
    inv = Invitation(
        email="newclient@example.com",
        tenant_name="New Client",
        inviter_user_id=admin.id,
        token_hash="a" * 64,
    )
    db_session.add(inv)
    await db_session.flush()
    await db_session.refresh(inv)
    delta = inv.expires_at - inv.created_at
    # Allow a wide window because both defaults evaluate server-side at slightly
    # different statement timestamps; just confirm it's ~7 days.
    assert 6.5 * 86400 < delta.total_seconds() < 7.5 * 86400
    assert inv.status == "pending"


async def test_platform_credential_round_trip(db_session):
    tenant = await _seed_tenant(db_session, slug="cred-test")
    admin = await _seed_admin_user(db_session, email="cred-admin@uponai.com")
    cred = PlatformCredential(
        tenant_id=tenant.id,
        label="Old Viirtue platform",
        role="source",
        base_url="https://old.example.com",
        auth_method="oauth2_password_grant",
        encrypted_dek=b"dek-cipher",
        encrypted_payload=b"payload-cipher",
        iv=b"iv-bytes",
        auth_tag=b"tag-bytes",
        created_by_user_id=admin.id,
    )
    db_session.add(cred)
    await db_session.flush()

    found = (
        await db_session.execute(select(PlatformCredential).where(PlatformCredential.id == cred.id))
    ).scalar_one()
    assert found.role == "source"
    assert found.encrypted_dek == b"dek-cipher"


async def test_domain_mapping_postscript_override_requires_destination(db_session):
    tenant = await _seed_tenant(db_session, slug="dm-test")
    admin = await _seed_admin_user(db_session, email="dm-admin@uponai.com")
    bad = DomainMapping(
        tenant_id=tenant.id,
        source_domain="src.example.com",
        destination_domain="dst.example.com",
        same_domain_name=False,
        postscript_strategy="override",
        source_postscript=".mv",
        destination_postscript=None,
        created_by_user_id=admin.id,
    )
    db_session.add(bad)
    with pytest.raises(IntegrityError):
        await db_session.flush()


async def test_domain_mapping_soft_delete_allows_recreation(db_session):
    """The partial unique index on (tenant_id, source_domain) WHERE deleted_at
    IS NULL should permit re-creating a mapping after the prior is soft-deleted.
    """
    tenant = await _seed_tenant(db_session, slug="dm-resurrect")
    admin = await _seed_admin_user(db_session, email="dm-r@uponai.com")
    first = DomainMapping(
        tenant_id=tenant.id,
        source_domain="resurrect.example.com",
        destination_domain="dst.example.com",
        same_domain_name=False,
        postscript_strategy="keep",
        created_by_user_id=admin.id,
    )
    db_session.add(first)
    await db_session.flush()

    # Direct UPDATE bypasses the tenant-scoping read filter and triggers the
    # updated_at trigger; that's fine — we're testing the partial index here.
    await db_session.execute(
        text("UPDATE domain_mappings SET deleted_at = now() WHERE id = :id"),
        {"id": first.id},
    )

    second = DomainMapping(
        tenant_id=tenant.id,
        source_domain="resurrect.example.com",
        destination_domain="dst2.example.com",
        same_domain_name=False,
        postscript_strategy="keep",
        created_by_user_id=admin.id,
    )
    db_session.add(second)
    # No IntegrityError expected: prior row is soft-deleted, partial index allows.
    await db_session.flush()


async def test_audit_log_insert_succeeds(db_session):
    """audit_log accepts INSERT (the immutability trigger only blocks UPDATE/DELETE)."""
    tenant = await _seed_tenant(db_session, slug="audit-insert")
    admin = await _seed_admin_user(db_session, email="audit@uponai.com")
    entry = AuditLog(
        tenant_id=tenant.id,
        actor_user_id=admin.id,
        actor_role="uponai_admin",
        action="tenant.created",
        target_type="tenant",
        target_id=tenant.id,
        audit_metadata={"slug": "audit-insert"},
    )
    db_session.add(entry)
    await db_session.flush()

    found = (await db_session.execute(select(AuditLog).where(AuditLog.id == entry.id))).scalar_one()
    assert found.action == "tenant.created"
    assert found.audit_metadata == {"slug": "audit-insert"}
