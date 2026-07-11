"""Tenant scoping enforcement tests.

The do_orm_execute hook in app.db.events should:
- raise TenantContextMissingError on SELECT against any TenantMixin model when
  current_tenant_id_var is unset and app_env is dev/test;
- silently filter by an unreachable UUID (returning empty) when app_env is prod;
- and, when set, restrict every SELECT to rows whose tenant_id matches the
  current context.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import select, text

from app.config import settings
from app.db.tenant_context import (
    TenantContextMissingError,
    current_tenant_id_var,
)
from app.models import AuditLog, DomainMapping, PlatformCredential, Tenant, User


async def _new_tenant(db_session, slug: str) -> Tenant:
    t = Tenant(name=slug.title(), slug=slug)
    db_session.add(t)
    await db_session.flush()
    return t


async def _seed_admin(db_session, email: str) -> str:
    """Insert a uponai_admin user via raw SQL (bypasses tenant scoping for setup).
    Returns the user id as a UUID string."""
    user_id = (
        await db_session.execute(
            text(
                """
                INSERT INTO users (id, external_id, email, name, role, tenant_id)
                VALUES (gen_random_uuid(), :ext, :email, 'Admin', 'uponai_admin', NULL)
                RETURNING id
                """
            ),
            {"ext": f"auth0|{uuid4()}", "email": email},
        )
    ).scalar_one()
    return str(user_id)


async def test_select_without_context_raises_in_dev(db_session):
    """The `tenants` table itself is the tenant lookup (no tenant_id column),
    so it does NOT trigger scoping. The hook applies only to TenantMixin
    subclasses: User, PlatformCredential, DomainMapping, AuditLog.
    """
    current_tenant_id_var.set(None)
    assert settings.app_env in ("development", "test", "testing")
    with pytest.raises(TenantContextMissingError):
        await db_session.execute(select(PlatformCredential))


async def test_select_without_context_raises_for_each_tenant_model(db_session):
    current_tenant_id_var.set(None)
    for model in (User, PlatformCredential, DomainMapping, AuditLog):
        with pytest.raises(TenantContextMissingError):
            await db_session.execute(select(model))


async def test_tenants_table_is_not_tenant_scoped(db_session):
    """Sanity: querying `tenants` itself doesn't require a tenant context,
    because `tenants` is the lookup, not a scoped child table."""
    current_tenant_id_var.set(None)
    # Should NOT raise. May return empty rows.
    result = await db_session.execute(select(Tenant))
    _ = result.scalars().all()


async def test_filter_isolates_per_tenant(db_session):
    """Two tenants, one credential each — each tenant's query returns only
    its own row."""
    tenant_a = await _new_tenant(db_session, "scoping-a")
    tenant_b = await _new_tenant(db_session, "scoping-b")
    admin_id = await _seed_admin(db_session, "scoping-admin@uponai.com")

    # Insert one credential per tenant (raw SQL; tenant_id filter does not
    # apply to INSERT).
    for tid, label in ((tenant_a.id, "A-cred"), (tenant_b.id, "B-cred")):
        await db_session.execute(
            text(
                """
                INSERT INTO platform_credentials
                  (id, tenant_id, label, role, base_url, auth_method,
                   encrypted_dek, encrypted_payload, iv, auth_tag,
                   created_by_user_id)
                VALUES
                  (gen_random_uuid(), :tid, :label, 'source', 'https://x',
                   'api_key', '\\x00', '\\x00', '\\x00', '\\x00', :uid)
                """
            ),
            {"tid": tid, "label": label, "uid": admin_id},
        )

    current_tenant_id_var.set(tenant_a.id)
    a_rows = (await db_session.execute(select(PlatformCredential))).scalars().all()
    assert len(a_rows) == 1
    assert a_rows[0].label == "A-cred"

    current_tenant_id_var.set(tenant_b.id)
    b_rows = (await db_session.execute(select(PlatformCredential))).scalars().all()
    assert len(b_rows) == 1
    assert b_rows[0].label == "B-cred"


async def test_prod_env_returns_empty_when_context_missing(db_session, monkeypatch):
    """In production, missing context must NOT raise — it should silently
    filter to an unreachable UUID, which yields zero rows. This protects users
    from a hard 500 if the auth middleware ever leaves context unset."""
    monkeypatch.setattr(settings, "app_env", "production")
    current_tenant_id_var.set(None)

    rows = (await db_session.execute(select(PlatformCredential))).scalars().all()
    assert rows == []
