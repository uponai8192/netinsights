"""Admin invitation endpoints: create, list, revoke; auth + auditing checks.

All tests run offline. JWT minting + JWKS patching come from conftest fixtures.
"""

from __future__ import annotations

import hashlib
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import select, text

from app.models.audit_log import AuditLog
from app.models.invitation import Invitation


async def _seed_tenant(db_session, slug: str) -> UUID:
    tid = uuid4()
    await db_session.execute(
        text("INSERT INTO tenants (id, name, slug) VALUES (:id, :name, :slug)"),
        {"id": tid, "name": slug.title(), "slug": slug},
    )
    return tid


async def _seed_user(
    db_session,
    *,
    external_id: str,
    email: str,
    role: str,
    tenant_id: UUID | None,
) -> UUID:
    user_id = uuid4()
    await db_session.execute(
        text(
            """
            INSERT INTO users (id, external_id, email, name, role, tenant_id)
            VALUES (:id, :ext, :email, :name, :role, :tid)
            """
        ),
        {
            "id": user_id,
            "ext": external_id,
            "email": email,
            "name": email,
            "role": role,
            "tid": tenant_id,
        },
    )
    return user_id


async def _create_invitation(
    client,
    make_jwt,
    *,
    email: str = "client@acme.com",
    tenant_name: str = "Acme Telecom",
) -> tuple[dict, str]:
    """POST a new invitation. Returns (response_body, admin_jwt).

    Each call mints a fresh admin identity (unique sub + email), so callers
    can run the helper repeatedly inside one test without tripping the unique
    constraint on ``users.email``. Hand the returned token back into a second
    request when the test needs to act as the same admin again.
    """
    admin_token = make_jwt(
        sub=f"auth0|{uuid4().hex}",
        email=f"admin-{uuid4().hex}@uponai.com",
        roles=["uponai_admin"],
    )
    resp = await client.post(
        "/api/admin/invitations",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"email": email, "tenant_name": tenant_name},
    )
    assert resp.status_code == 201, resp.text
    return resp.json(), admin_token


# ----- happy path -------------------------------------------------------------


async def test_admin_can_create_invitation(client, make_jwt, db_session):
    body, _admin_token = await _create_invitation(client, make_jwt)

    assert body["email"] == "client@acme.com"
    assert body["tenant_name"] == "Acme Telecom"
    assert body["status"] == "pending"
    assert body["accepted_at"] is None
    assert body["token"], "raw token must be returned on create"
    assert body["signup_url"], "signup_url must be returned on create"
    assert body["signup_url"].endswith(f"?token={body['token']}")

    inv = await db_session.scalar(select(Invitation).where(Invitation.id == UUID(body["id"])))
    assert inv is not None
    assert inv.token_hash == hashlib.sha256(body["token"].encode()).hexdigest()
    assert inv.status == "pending"


async def test_token_is_hashed_in_db_not_stored_raw(client, make_jwt, db_session):
    body, _ = await _create_invitation(client, make_jwt)
    raw_token: str = body["token"]
    inv = await db_session.scalar(select(Invitation).where(Invitation.id == UUID(body["id"])))
    assert inv is not None
    assert raw_token not in inv.token_hash
    assert inv.token_hash == hashlib.sha256(raw_token.encode()).hexdigest()


async def test_email_is_lowercased(client, make_jwt, db_session):
    body, _ = await _create_invitation(
        client, make_jwt, email="Mixed.Case@ACME.com", tenant_name="X"
    )
    assert body["email"] == "mixed.case@acme.com"
    inv = await db_session.scalar(select(Invitation).where(Invitation.id == UUID(body["id"])))
    assert inv is not None
    assert inv.email == "mixed.case@acme.com"


async def test_invitation_expires_at_default_7_days(client, make_jwt, db_session):
    body, _ = await _create_invitation(client, make_jwt)
    inv = await db_session.scalar(select(Invitation).where(Invitation.id == UUID(body["id"])))
    assert inv is not None
    delta = inv.expires_at - inv.created_at
    # Allow a wide window: anything roughly 7 days is fine.
    assert timedelta(days=6, hours=23) <= delta <= timedelta(days=7, hours=1)


async def test_audit_log_records_invitation_created(client, make_jwt, db_session):
    body, _ = await _create_invitation(client, make_jwt)
    rows = await db_session.scalars(
        select(AuditLog)
        .where(AuditLog.action == "invitation.created")
        .where(AuditLog.target_id == UUID(body["id"]))
        .execution_options(skip_tenant_scoping=True)
    )
    rows_list = list(rows)
    assert len(rows_list) == 1
    audit_row = rows_list[0]
    assert audit_row.actor_role == "uponai_admin"
    assert audit_row.audit_metadata["email"] == "client@acme.com"
    assert audit_row.audit_metadata["tenant_name"] == "Acme Telecom"


# ----- listing ----------------------------------------------------------------


async def test_admin_can_list_invitations(client, make_jwt):
    # Reuse the same admin JWT (same sub) so both invitations have the same
    # inviter_user_id — the second call goes through the role-sync branch.
    admin_sub = f"auth0|{uuid4().hex}"
    admin_email = f"admin-{uuid4().hex}@uponai.com"
    token = make_jwt(sub=admin_sub, email=admin_email, roles=["uponai_admin"])

    for tenant_name in ("Acme", "BetaCorp"):
        resp = await client.post(
            "/api/admin/invitations",
            headers={"Authorization": f"Bearer {token}"},
            json={"email": f"{tenant_name.lower()}@x.com", "tenant_name": tenant_name},
        )
        assert resp.status_code == 201, resp.text

    list_resp = await client.get(
        "/api/admin/invitations",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert list_resp.status_code == 200
    rows = list_resp.json()
    assert len(rows) >= 2
    # List endpoint never reveals the raw token or signup URL.
    for row in rows:
        assert row["token"] is None
        assert row["signup_url"] is None
    # Ordered by created_at desc — newest first.
    timestamps = [r["created_at"] for r in rows]
    assert timestamps == sorted(timestamps, reverse=True)


# ----- revoke -----------------------------------------------------------------


async def test_admin_can_revoke_pending_invitation(client, make_jwt, db_session):
    body, admin_token = await _create_invitation(client, make_jwt)
    invitation_id = body["id"]
    resp = await client.post(
        f"/api/admin/invitations/{invitation_id}/revoke",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert resp.status_code == 204

    inv = await db_session.scalar(select(Invitation).where(Invitation.id == UUID(invitation_id)))
    assert inv is not None
    assert inv.status == "revoked"

    audit_rows = list(
        await db_session.scalars(
            select(AuditLog)
            .where(AuditLog.action == "invitation.revoked")
            .where(AuditLog.target_id == UUID(invitation_id))
            .execution_options(skip_tenant_scoping=True)
        )
    )
    assert len(audit_rows) == 1


async def test_revoke_non_pending_returns_409(client, make_jwt, db_session):
    body, admin_token = await _create_invitation(client, make_jwt)
    # Flip to accepted directly.
    await db_session.execute(
        text("UPDATE invitations SET status='accepted' WHERE id=:id"),
        {"id": UUID(body["id"])},
    )
    await db_session.flush()
    resp = await client.post(
        f"/api/admin/invitations/{body['id']}/revoke",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert resp.status_code == 409
    assert "accepted" in resp.json()["detail"]


async def test_revoke_nonexistent_returns_404(client, make_jwt):
    token = make_jwt(
        sub=f"auth0|{uuid4().hex}",
        email=f"admin-{uuid4().hex}@uponai.com",
        roles=["uponai_admin"],
    )
    resp = await client.post(
        f"/api/admin/invitations/{uuid4()}/revoke",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 404


# ----- authorization ----------------------------------------------------------


async def test_anonymous_401_on_create(client):
    resp = await client.post(
        "/api/admin/invitations", json={"email": "x@y.com", "tenant_name": "X"}
    )
    assert resp.status_code == 401


async def test_tenant_user_403_on_create(client, make_jwt, db_session):
    sub = f"auth0|{uuid4().hex}"
    tenant_id = await _seed_tenant(db_session, "tenant-403-create")
    await _seed_user(
        db_session,
        external_id=sub,
        email="t@x.com",
        role="tenant_user",
        tenant_id=tenant_id,
    )
    token = make_jwt(sub=sub, roles=["tenant_user"], tenant_id=str(tenant_id))
    resp = await client.post(
        "/api/admin/invitations",
        headers={"Authorization": f"Bearer {token}"},
        json={"email": "x@y.com", "tenant_name": "X"},
    )
    assert resp.status_code == 403


async def test_tenant_user_403_on_list(client, make_jwt, db_session):
    sub = f"auth0|{uuid4().hex}"
    tenant_id = await _seed_tenant(db_session, "tenant-403-list")
    await _seed_user(
        db_session,
        external_id=sub,
        email="t@x.com",
        role="tenant_user",
        tenant_id=tenant_id,
    )
    token = make_jwt(sub=sub, roles=["tenant_user"], tenant_id=str(tenant_id))
    resp = await client.get(
        "/api/admin/invitations",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 403


async def test_tenant_user_403_on_revoke(client, make_jwt, db_session):
    body, _admin_token = await _create_invitation(client, make_jwt)

    sub = f"auth0|{uuid4().hex}"
    tenant_id = await _seed_tenant(db_session, "tenant-403-revoke")
    await _seed_user(
        db_session,
        external_id=sub,
        email="t@x.com",
        role="tenant_user",
        tenant_id=tenant_id,
    )
    token = make_jwt(sub=sub, roles=["tenant_user"], tenant_id=str(tenant_id))
    resp = await client.post(
        f"/api/admin/invitations/{body['id']}/revoke",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 403
