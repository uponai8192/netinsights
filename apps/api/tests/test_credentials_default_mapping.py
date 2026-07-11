"""Default-mapping rule on platform_credentials (Phase 2-vi.2b).

Service- and route-layer coverage for GET / PUT
/api/credentials/{id}/default-mapping. The rule lives on source
credentials and feeds the capture-mapping endpoint (tested in
test_source_domains_routes.py); these tests focus on the rule itself —
validation invariants, audit semantics, no-op writes.

Credentials are seeded directly via SQL (not through the create_credential
service) so the tests don't pay the KMS / probe cost — those code paths
are covered by test_credentials_routes.py / test_credentials_service.py.
The encrypted_* blobs are filled with junk because nothing under test
reads them.
"""

from __future__ import annotations

from uuid import UUID, uuid4

from sqlalchemy import select, text

from app.db.tenant_context import current_tenant_id_var
from app.models.audit_log import AuditLog
from app.models.platform_credential import PlatformCredential
from app.services import credentials as credentials_service
from tests.helpers import seed_admin_user, seed_tenant, seed_tenant_user


async def _insert_credential(
    db_session,
    *,
    tenant_id: UUID,
    user_id: UUID,
    role: str = "source",
    label: str = "Source",
) -> UUID:
    """Insert a minimal platform_credentials row. Junk blobs — these
    columns aren't read by any code under test in this module."""
    cred_id = uuid4()
    await db_session.execute(
        text(
            """
            INSERT INTO platform_credentials
              (id, tenant_id, label, role, base_url, auth_method,
               encrypted_dek, encrypted_payload, iv, auth_tag,
               created_by_user_id)
            VALUES (:id, :tid, :label, :role,
                    'https://portal.example.com/ns-api/v2',
                    'oauth2_password_grant',
                    :blob, :blob, :iv, :tag, :uid)
            """
        ),
        {
            "id": cred_id,
            "tid": tenant_id,
            "label": label,
            "role": role,
            "blob": b"x" * 16,
            "iv": b"x" * 12,
            "tag": b"x" * 16,
            "uid": user_id,
        },
    )
    return cred_id


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# ----- service layer ---------------------------------------------------------


async def test_get_default_mapping_unset_returns_empty_snapshot(db_session):
    tid = await seed_tenant(db_session, slug=f"ds-{uuid4().hex[:6]}")
    uid = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)
    cred_id = await _insert_credential(db_session, tenant_id=tid, user_id=uid)

    snap = await credentials_service.get_default_mapping(db_session, cred_id)

    assert snap is not None
    assert snap.credential_id == cred_id
    assert snap.destination_credential_id is None
    assert snap.same_domain_name is None
    assert snap.postscript_strategy is None
    assert snap.destination_postscript is None
    assert snap.is_configured is False


async def test_get_default_mapping_missing_credential_returns_none(db_session, tenant_ctx):
    snap = await credentials_service.get_default_mapping(db_session, uuid4())
    assert snap is None


async def test_set_default_mapping_keep_strategy_persists(db_session):
    tid = await seed_tenant(db_session, slug=f"ds-{uuid4().hex[:6]}")
    uid = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)
    cred_id = await _insert_credential(db_session, tenant_id=tid, user_id=uid)

    snap = await credentials_service.set_default_mapping(
        db_session,
        cred_id,
        destination_credential_id=None,
        same_domain_name=True,
        postscript_strategy="keep",
        destination_postscript=None,
        actor_user_id=uid,
        actor_role="uponai_admin",
        ip="127.0.0.1",
        user_agent="pytest",
    )

    assert snap is not None
    assert snap.is_configured is True
    assert snap.same_domain_name is True
    assert snap.postscript_strategy == "keep"
    assert snap.destination_postscript is None


async def test_set_default_mapping_override_requires_destination_postscript(db_session):
    tid = await seed_tenant(db_session, slug=f"ds-{uuid4().hex[:6]}")
    uid = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)
    cred_id = await _insert_credential(db_session, tenant_id=tid, user_id=uid)

    import pytest

    with pytest.raises(ValueError, match="destination_postscript is required"):
        await credentials_service.set_default_mapping(
            db_session,
            cred_id,
            destination_credential_id=None,
            same_domain_name=True,
            postscript_strategy="override",
            destination_postscript=None,
            actor_user_id=uid,
            actor_role="uponai_admin",
            ip=None,
            user_agent=None,
        )


async def test_set_default_mapping_keep_rejects_destination_postscript(db_session):
    tid = await seed_tenant(db_session, slug=f"ds-{uuid4().hex[:6]}")
    uid = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)
    cred_id = await _insert_credential(db_session, tenant_id=tid, user_id=uid)

    import pytest

    with pytest.raises(ValueError, match="must be null when postscript_strategy='keep'"):
        await credentials_service.set_default_mapping(
            db_session,
            cred_id,
            destination_credential_id=None,
            same_domain_name=True,
            postscript_strategy="keep",
            destination_postscript=".strayvalue",
            actor_user_id=uid,
            actor_role="uponai_admin",
            ip=None,
            user_agent=None,
        )


async def test_set_default_mapping_same_domain_false_rejected(db_session):
    tid = await seed_tenant(db_session, slug=f"ds-{uuid4().hex[:6]}")
    uid = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)
    cred_id = await _insert_credential(db_session, tenant_id=tid, user_id=uid)

    import pytest

    with pytest.raises(ValueError, match="same_domain_name=True"):
        await credentials_service.set_default_mapping(
            db_session,
            cred_id,
            destination_credential_id=None,
            same_domain_name=False,
            postscript_strategy="keep",
            destination_postscript=None,
            actor_user_id=uid,
            actor_role="uponai_admin",
            ip=None,
            user_agent=None,
        )


async def test_set_default_mapping_on_destination_credential_rejected(db_session):
    tid = await seed_tenant(db_session, slug=f"ds-{uuid4().hex[:6]}")
    uid = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)
    dest_cred_id = await _insert_credential(
        db_session, tenant_id=tid, user_id=uid, role="destination", label="Dest"
    )

    import pytest

    with pytest.raises(ValueError, match="role='destination'"):
        await credentials_service.set_default_mapping(
            db_session,
            dest_cred_id,
            destination_credential_id=None,
            same_domain_name=True,
            postscript_strategy="keep",
            destination_postscript=None,
            actor_user_id=uid,
            actor_role="uponai_admin",
            ip=None,
            user_agent=None,
        )


async def test_set_default_mapping_with_destination_credential_persists(db_session):
    tid = await seed_tenant(db_session, slug=f"ds-{uuid4().hex[:6]}")
    uid = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)
    src_cred_id = await _insert_credential(db_session, tenant_id=tid, user_id=uid, role="source")
    dest_cred_id = await _insert_credential(
        db_session, tenant_id=tid, user_id=uid, role="destination", label="Dest"
    )

    snap = await credentials_service.set_default_mapping(
        db_session,
        src_cred_id,
        destination_credential_id=dest_cred_id,
        same_domain_name=True,
        postscript_strategy="override",
        destination_postscript=".newportal",
        actor_user_id=uid,
        actor_role="uponai_admin",
        ip=None,
        user_agent=None,
    )

    assert snap is not None
    assert snap.destination_credential_id == dest_cred_id
    assert snap.destination_postscript == ".newportal"


async def test_set_default_mapping_with_source_role_destination_rejected(db_session):
    tid = await seed_tenant(db_session, slug=f"ds-{uuid4().hex[:6]}")
    uid = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)
    src_cred_id = await _insert_credential(db_session, tenant_id=tid, user_id=uid, role="source")
    other_src_cred_id = await _insert_credential(
        db_session, tenant_id=tid, user_id=uid, role="source", label="OtherSource"
    )

    import pytest

    with pytest.raises(ValueError, match="role must be 'destination'"):
        await credentials_service.set_default_mapping(
            db_session,
            src_cred_id,
            destination_credential_id=other_src_cred_id,
            same_domain_name=True,
            postscript_strategy="keep",
            destination_postscript=None,
            actor_user_id=uid,
            actor_role="uponai_admin",
            ip=None,
            user_agent=None,
        )


async def test_set_default_mapping_noop_does_not_audit(db_session):
    tid = await seed_tenant(db_session, slug=f"ds-{uuid4().hex[:6]}")
    uid = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)
    cred_id = await _insert_credential(db_session, tenant_id=tid, user_id=uid)

    await credentials_service.set_default_mapping(
        db_session,
        cred_id,
        destination_credential_id=None,
        same_domain_name=True,
        postscript_strategy="keep",
        destination_postscript=None,
        actor_user_id=uid,
        actor_role="uponai_admin",
        ip=None,
        user_agent=None,
    )
    # Second call with identical values: no audit row added.
    await credentials_service.set_default_mapping(
        db_session,
        cred_id,
        destination_credential_id=None,
        same_domain_name=True,
        postscript_strategy="keep",
        destination_postscript=None,
        actor_user_id=uid,
        actor_role="uponai_admin",
        ip=None,
        user_agent=None,
    )

    audits = list(
        await db_session.scalars(
            select(AuditLog).where(
                AuditLog.target_id == cred_id,
                AuditLog.action == "credential.default_mapping_updated",
            )
        )
    )
    assert len(audits) == 1


# ----- route layer -----------------------------------------------------------


async def test_get_default_mapping_route_returns_unset_shape(client, make_jwt, db_session):
    tid, uid, token = await seed_tenant_user(db_session, make_jwt)
    cred_id = await _insert_credential(db_session, tenant_id=tid, user_id=uid)
    await db_session.commit()

    resp = await client.get(f"/api/credentials/{cred_id}/default-mapping", headers=_auth(token))

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["credential_id"] == str(cred_id)
    assert body["destination_credential_id"] is None
    assert body["same_domain_name"] is None
    assert body["postscript_strategy"] is None
    assert body["destination_postscript"] is None
    assert body["is_configured"] is False


async def test_put_default_mapping_route_happy_path(client, make_jwt, db_session):
    tid, uid, token = await seed_tenant_user(db_session, make_jwt)
    cred_id = await _insert_credential(db_session, tenant_id=tid, user_id=uid)
    await db_session.commit()

    resp = await client.put(
        f"/api/credentials/{cred_id}/default-mapping",
        headers=_auth(token),
        json={
            "destination_credential_id": None,
            "same_domain_name": True,
            "postscript_strategy": "keep",
            "destination_postscript": None,
        },
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["same_domain_name"] is True
    assert body["postscript_strategy"] == "keep"
    assert body["is_configured"] is True

    # Verify persistence — fetch the row back through the model. The
    # tenant-scope listener requires current_tenant_id_var to be set on
    # the verification thread (the route's own session set+reset it
    # internally; the test thread doesn't inherit that).
    current_tenant_id_var.set(tid)
    cred = await db_session.scalar(
        select(PlatformCredential).where(PlatformCredential.id == cred_id)
    )
    assert cred is not None
    assert cred.default_same_domain_name is True
    assert cred.default_postscript_strategy == "keep"


async def test_put_default_mapping_route_override_validation(client, make_jwt, db_session):
    tid, uid, token = await seed_tenant_user(db_session, make_jwt)
    cred_id = await _insert_credential(db_session, tenant_id=tid, user_id=uid)
    await db_session.commit()

    resp = await client.put(
        f"/api/credentials/{cred_id}/default-mapping",
        headers=_auth(token),
        json={
            "destination_credential_id": None,
            "same_domain_name": True,
            "postscript_strategy": "override",
            "destination_postscript": None,
        },
    )

    assert resp.status_code == 422, resp.text
    assert "destination_postscript is required" in resp.text


async def test_put_default_mapping_route_404_for_missing_credential(client, make_jwt, db_session):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    resp = await client.put(
        f"/api/credentials/{uuid4()}/default-mapping",
        headers=_auth(token),
        json={
            "destination_credential_id": None,
            "same_domain_name": True,
            "postscript_strategy": "keep",
            "destination_postscript": None,
        },
    )
    assert resp.status_code == 404, resp.text
