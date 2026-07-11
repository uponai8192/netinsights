"""Public signup endpoints: GET/POST /signup/{token}.

Auth0 Management API calls are stubbed via the ``mock_auth0`` fixture so tests
never touch the network. The fixture also tracks every Auth0 side effect
(create / role / metadata / delete) so tests can assert on it.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text

from app.auth.management_api import ManagementApiError
from app.models.audit_log import AuditLog
from app.models.invitation import Invitation
from app.models.tenant import Tenant
from app.models.user import User

# ----- mock Auth0 -------------------------------------------------------------


@dataclass
class Auth0State:
    created: list[dict] = field(default_factory=list)
    roles_assigned: list[tuple[str, str]] = field(default_factory=list)
    metadata: list[tuple[str, dict]] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    fail_at_role_assignment: bool = False
    fail_delete: bool = False


@pytest.fixture
def mock_auth0(monkeypatch) -> Auth0State:
    state = Auth0State()

    def fake_create_user(email: str, password: str, name: str) -> dict:
        uid = f"auth0|{uuid4().hex}"
        record = {"user_id": uid, "email": email, "name": name}
        state.created.append(record)
        return record

    def fake_assign_role(user_id: str, role_name: str) -> None:
        if state.fail_at_role_assignment:
            raise ManagementApiError("simulated Auth0 role assignment failure")
        state.roles_assigned.append((user_id, role_name))

    def fake_set_metadata(user_id: str, metadata: dict) -> None:
        state.metadata.append((user_id, metadata))

    def fake_delete_user(user_id: str) -> None:
        if state.fail_delete:
            raise ManagementApiError("simulated Auth0 delete failure")
        state.deleted.append(user_id)

    monkeypatch.setattr("app.routers.signup.create_user", fake_create_user)
    monkeypatch.setattr("app.routers.signup.assign_role_to_user", fake_assign_role)
    monkeypatch.setattr("app.routers.signup.set_user_app_metadata", fake_set_metadata)
    monkeypatch.setattr("app.routers.signup.delete_user", fake_delete_user)
    return state


# ----- helpers ---------------------------------------------------------------


def _hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


async def _seed_admin(db_session) -> UUID:
    admin_id = uuid4()
    await db_session.execute(
        text(
            """
            INSERT INTO users (id, external_id, email, name, role, tenant_id)
            VALUES (:id, :ext, :email, :name, 'uponai_admin', NULL)
            """
        ),
        {
            "id": admin_id,
            "ext": f"auth0|{uuid4().hex}",
            "email": f"admin-{uuid4().hex}@uponai.com",
            "name": "Admin",
        },
    )
    return admin_id


async def _seed_invitation(
    db_session,
    inviter_user_id: UUID,
    *,
    email: str = "client@acme.com",
    tenant_name: str = "Acme Telecom",
    status: str = "pending",
    expires_in: timedelta = timedelta(days=7),
) -> tuple[UUID, str]:
    raw = secrets.token_urlsafe(32)
    invitation_id = uuid4()
    await db_session.execute(
        text(
            """
            INSERT INTO invitations
              (id, email, tenant_name, inviter_user_id, token_hash, status, expires_at)
            VALUES
              (:id, :email, :tenant_name, :inviter, :token_hash, :status,
               now() + :expires_in)
            """
        ),
        {
            "id": invitation_id,
            "email": email,
            "tenant_name": tenant_name,
            "inviter": inviter_user_id,
            "token_hash": _hash_token(raw),
            "status": status,
            "expires_in": expires_in,
        },
    )
    return invitation_id, raw


# ----- GET /signup/{token} ----------------------------------------------------


async def test_get_signup_valid_token_returns_invite_details(client, db_session):
    admin = await _seed_admin(db_session)
    _inv_id, raw = await _seed_invitation(db_session, admin)
    await db_session.commit()

    resp = await client.get(f"/api/signup/{raw}")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["email"] == "client@acme.com"
    assert body["tenant_name"] == "Acme Telecom"
    assert body["expires_at"] is not None


async def test_get_signup_invalid_token_returns_404(client):
    resp = await client.get(f"/api/signup/{secrets.token_urlsafe(32)}")
    assert resp.status_code == 404
    assert resp.json()["detail"] == "invitation not found or expired"


async def test_get_signup_expired_token_returns_404(client, db_session):
    admin = await _seed_admin(db_session)
    _inv_id, raw = await _seed_invitation(db_session, admin, expires_in=timedelta(days=-1))
    await db_session.commit()
    resp = await client.get(f"/api/signup/{raw}")
    assert resp.status_code == 404


async def test_get_signup_accepted_token_returns_404(client, db_session):
    admin = await _seed_admin(db_session)
    _inv_id, raw = await _seed_invitation(db_session, admin, status="accepted")
    await db_session.commit()
    resp = await client.get(f"/api/signup/{raw}")
    assert resp.status_code == 404


async def test_get_signup_revoked_token_returns_404(client, db_session):
    admin = await _seed_admin(db_session)
    _inv_id, raw = await _seed_invitation(db_session, admin, status="revoked")
    await db_session.commit()
    resp = await client.get(f"/api/signup/{raw}")
    assert resp.status_code == 404


# ----- POST /signup/{token} — happy path --------------------------------------


async def test_post_signup_creates_tenant_user_and_accepts_invitation(
    client, db_session, mock_auth0
):
    admin = await _seed_admin(db_session)
    invitation_id, raw = await _seed_invitation(db_session, admin)
    await db_session.commit()

    resp = await client.post(
        f"/api/signup/{raw}",
        json={"name": "New Client", "password": "CorrectHorseBatteryStaple1"},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["message"] == "Signup complete, please log in"
    new_tenant_id = UUID(body["tenant_id"])
    new_user_id = UUID(body["user_id"])

    # mock_auth0 side effects
    assert len(mock_auth0.created) == 1
    auth0_user_id = mock_auth0.created[0]["user_id"]
    assert mock_auth0.created[0]["email"] == "client@acme.com"
    assert mock_auth0.roles_assigned == [(auth0_user_id, "tenant_user")]
    assert mock_auth0.metadata == [(auth0_user_id, {"tenant_id": str(new_tenant_id)})]
    assert mock_auth0.deleted == []

    # DB writes
    tenant = await db_session.scalar(select(Tenant).where(Tenant.id == new_tenant_id))
    assert tenant is not None
    assert tenant.name == "Acme Telecom"
    assert tenant.slug == "acme-telecom"

    user = await db_session.scalar(
        select(User).where(User.id == new_user_id).execution_options(skip_tenant_scoping=True)
    )
    assert user is not None
    assert user.role == "tenant_user"
    assert user.tenant_id == new_tenant_id
    assert user.external_id == auth0_user_id
    assert user.email == "client@acme.com"

    inv = await db_session.scalar(select(Invitation).where(Invitation.id == invitation_id))
    assert inv is not None
    assert inv.status == "accepted"
    assert inv.accepted_at is not None
    assert inv.accepted_by_user_id == new_user_id

    # Audit rows from the signup flow
    audit_actions = sorted(
        a.action
        for a in await db_session.scalars(
            select(AuditLog)
            .where(AuditLog.tenant_id == new_tenant_id)
            .execution_options(skip_tenant_scoping=True)
        )
    )
    assert audit_actions == [
        "invitation.accepted",
        "tenant.created",
        "user.signed_up",
    ]


# ----- POST /signup/{token} — rollback ---------------------------------------


async def test_post_signup_rolls_back_on_mid_flow_failure(client, db_session, mock_auth0):
    """Simulate an Auth0 role-assignment failure after user creation. The
    handler must delete the orphaned Auth0 user and roll back the DB. The
    invitation must remain pending so a retry is possible."""
    admin = await _seed_admin(db_session)
    invitation_id, raw = await _seed_invitation(db_session, admin)
    await db_session.commit()

    mock_auth0.fail_at_role_assignment = True

    resp = await client.post(
        f"/api/signup/{raw}",
        json={"name": "New Client", "password": "CorrectHorseBatteryStaple1"},
    )
    assert resp.status_code == 500

    # Auth0 side: user was created and then deleted.
    assert len(mock_auth0.created) == 1
    auth0_user_id = mock_auth0.created[0]["user_id"]
    assert mock_auth0.deleted == [auth0_user_id]

    # DB side: no new tenant or tenant_user; invitation still pending.
    tenants = list(await db_session.scalars(select(Tenant).where(Tenant.name == "Acme Telecom")))
    assert tenants == []

    users = list(
        await db_session.scalars(
            select(User)
            .where(User.role == "tenant_user")
            .execution_options(skip_tenant_scoping=True)
        )
    )
    assert users == []

    inv = await db_session.scalar(select(Invitation).where(Invitation.id == invitation_id))
    assert inv is not None
    assert inv.status == "pending"


# ----- POST /signup/{token} — slug collision ---------------------------------


async def test_post_signup_slug_collision_retries_with_suffix(client, db_session, mock_auth0):
    # Pre-seed a tenant with the slug we expect from sanitization.
    await db_session.execute(
        text("INSERT INTO tenants (name, slug) VALUES ('Existing', 'acme-telecom')")
    )
    admin = await _seed_admin(db_session)
    _inv_id, raw = await _seed_invitation(db_session, admin)
    await db_session.commit()

    resp = await client.post(
        f"/api/signup/{raw}",
        json={"name": "New Client", "password": "CorrectHorseBatteryStaple1"},
    )
    assert resp.status_code == 201, resp.text
    new_tenant_id = UUID(resp.json()["tenant_id"])
    tenant = await db_session.scalar(select(Tenant).where(Tenant.id == new_tenant_id))
    assert tenant is not None
    assert tenant.slug.startswith("acme-telecom-")
    assert len(tenant.slug) > len("acme-telecom")


# ----- POST /signup/{token} — one-shot ---------------------------------------


async def test_post_signup_uses_token_only_once(client, db_session, mock_auth0):
    admin = await _seed_admin(db_session)
    _inv_id, raw = await _seed_invitation(db_session, admin)
    await db_session.commit()

    first = await client.post(
        f"/api/signup/{raw}",
        json={"name": "New Client", "password": "CorrectHorseBatteryStaple1"},
    )
    assert first.status_code == 201, first.text

    second = await client.post(
        f"/api/signup/{raw}",
        json={"name": "Other Client", "password": "AnotherStrongPassword1"},
    )
    assert second.status_code == 404


# ----- POST /signup/{token} — input validation -------------------------------


async def test_post_signup_short_password_returns_422(client, db_session, mock_auth0):
    admin = await _seed_admin(db_session)
    _inv_id, raw = await _seed_invitation(db_session, admin)
    await db_session.commit()
    resp = await client.post(f"/api/signup/{raw}", json={"name": "X", "password": "short"})
    assert resp.status_code == 422


async def test_post_signup_unknown_token_returns_404(client, mock_auth0):
    resp = await client.post(
        f"/api/signup/{secrets.token_urlsafe(32)}",
        json={"name": "X", "password": "ValidPassword1!"},
    )
    assert resp.status_code == 404
    # The Auth0 user must NOT have been created.
    assert mock_auth0.created == []


# ----- expiry boundary --------------------------------------------------------


async def test_get_signup_just_expired_returns_404(client, db_session):
    """Confirm the real-time `expires_at <= now()` check fires for a row
    whose `expires_at` is one second in the past."""
    admin = await _seed_admin(db_session)
    invitation_id, raw = await _seed_invitation(db_session, admin)
    # Force expires_at to the past — bypass the server default.
    await db_session.execute(
        text("UPDATE invitations SET expires_at = :ts WHERE id = :id"),
        {"ts": datetime.now(UTC) - timedelta(seconds=1), "id": invitation_id},
    )
    await db_session.commit()
    resp = await client.get(f"/api/signup/{raw}")
    assert resp.status_code == 404
