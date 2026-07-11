"""DB-level CHECK constraints on platform_credentials.rate_limit_{rps,burst}.

Confirms migration 006 enforces "NULL or > 0" at the DB layer so a bad
application-layer insert can't sneak through.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError

from app.db.tenant_context import current_tenant_id_var
from app.models import PlatformCredential, Tenant, User


async def _seed(db_session):  # type: ignore[no-untyped-def]
    tenant = Tenant(name="RL", slug=f"rl-{uuid4().hex[:8]}")
    db_session.add(tenant)
    await db_session.flush()
    current_tenant_id_var.set(tenant.id)
    user = User(
        external_id=f"auth0|{uuid4()}",
        email=f"rl-{uuid4().hex[:8]}@uponai.com",
        name="RL Admin",
        role="uponai_admin",
        tenant_id=None,
    )
    db_session.add(user)
    await db_session.flush()
    return tenant, user


def _make_credential(tenant_id, user_id, **overrides):  # type: ignore[no-untyped-def]
    return PlatformCredential(
        tenant_id=tenant_id,
        label="probe",
        role="source",
        base_url="https://example.com",
        auth_method="oauth2_password_grant",
        encrypted_dek=b"x",
        encrypted_payload=b"y",
        iv=b"z",
        auth_tag=b"t",
        created_by_user_id=user_id,
        **overrides,
    )


async def test_both_null_accepted(db_session):
    tenant, admin = await _seed(db_session)
    db_session.add(_make_credential(tenant.id, admin.id))
    await db_session.flush()


async def test_positive_values_accepted(db_session):
    tenant, admin = await _seed(db_session)
    db_session.add(_make_credential(tenant.id, admin.id, rate_limit_rps=5, rate_limit_burst=10))
    await db_session.flush()


async def test_rate_limit_rps_zero_rejected(db_session):
    tenant, admin = await _seed(db_session)
    db_session.add(_make_credential(tenant.id, admin.id, rate_limit_rps=0))
    with pytest.raises(IntegrityError) as exc_info:
        await db_session.flush()
    assert (
        exc_info.value.orig.__cause__.constraint_name
        == "ck_platform_credentials_rate_limit_rps_positive"
    )


async def test_rate_limit_rps_negative_rejected(db_session):
    tenant, admin = await _seed(db_session)
    db_session.add(_make_credential(tenant.id, admin.id, rate_limit_rps=-1))
    with pytest.raises(IntegrityError) as exc_info:
        await db_session.flush()
    assert (
        exc_info.value.orig.__cause__.constraint_name
        == "ck_platform_credentials_rate_limit_rps_positive"
    )


async def test_rate_limit_burst_zero_rejected(db_session):
    tenant, admin = await _seed(db_session)
    db_session.add(_make_credential(tenant.id, admin.id, rate_limit_burst=0))
    with pytest.raises(IntegrityError) as exc_info:
        await db_session.flush()
    assert (
        exc_info.value.orig.__cause__.constraint_name
        == "ck_platform_credentials_rate_limit_burst_positive"
    )


async def test_rate_limit_burst_negative_rejected(db_session):
    tenant, admin = await _seed(db_session)
    db_session.add(_make_credential(tenant.id, admin.id, rate_limit_burst=-1))
    with pytest.raises(IntegrityError) as exc_info:
        await db_session.flush()
    assert (
        exc_info.value.orig.__cause__.constraint_name
        == "ck_platform_credentials_rate_limit_burst_positive"
    )
