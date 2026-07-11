"""Auth0 JWT validation, role enforcement, ContextVar reset, first-login behavior.

All tests run offline: the JWKS client is monkeypatched (autouse fixture in
conftest) to return our local RSA public key, and tokens are signed with the
matching private key. No network calls.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from uuid import UUID, uuid4

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import get_current_user
from app.db.session import get_session
from app.db.tenant_context import current_tenant_id_var
from app.models.user import User

# ----- helpers ----------------------------------------------------------------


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


async def _fetch_user(db_session, external_id: str) -> User | None:
    return await db_session.scalar(
        select(User)
        .where(User.external_id == external_id)
        .execution_options(skip_tenant_scoping=True)
    )


# ----- JWT validation ---------------------------------------------------------


async def test_missing_token_returns_401(client):
    resp = await client.get("/api/me")
    assert resp.status_code == 401
    assert "missing" in resp.json()["detail"].lower()


async def test_malformed_header_returns_401(client):
    resp = await client.get("/api/me", headers={"Authorization": "Foo bar"})
    assert resp.status_code == 401
    assert "malformed" in resp.json()["detail"].lower()


async def test_expired_token_returns_401(client, make_jwt):
    token = make_jwt(expired=True)
    resp = await client.get("/api/me", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401
    assert "expired" in resp.json()["detail"].lower()


async def test_wrong_audience_returns_401(client, make_jwt):
    token = make_jwt(audience="https://wrong-audience.example.com")
    resp = await client.get("/api/me", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401
    assert "audience" in resp.json()["detail"].lower()


async def test_wrong_issuer_returns_401(client, make_jwt):
    token = make_jwt(issuer="https://wrong-issuer.example.com/")
    resp = await client.get("/api/me", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401
    assert "issuer" in resp.json()["detail"].lower()


async def test_bad_signature_returns_401(client, make_jwt):
    # Mint a token signed with a DIFFERENT key. The JWKS client still returns
    # our test public key, so signature verification will fail.
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    other_pem = other_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    token = make_jwt(signing_key=other_pem)
    resp = await client.get("/api/me", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401
    assert "signature" in resp.json()["detail"].lower()


# ----- role enforcement -------------------------------------------------------


async def test_no_role_claim_returns_403(client, make_jwt, db_session):
    # Pre-seed a user so the lookup finds them; but JWT has no role.
    sub = f"auth0|{uuid4().hex}"
    tenant_id = await _seed_tenant(db_session, "no-role-tenant")
    await _seed_user(
        db_session,
        external_id=sub,
        email="noroles@example.com",
        role="tenant_user",
        tenant_id=tenant_id,
    )
    token = make_jwt(sub=sub, roles=[])
    resp = await client.get("/api/me", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 403
    assert "no role" in resp.json()["detail"].lower()


async def test_admin_endpoint_allows_admin(client, make_jwt):
    sub = f"auth0|{uuid4().hex}"
    token = make_jwt(sub=sub, email=f"admin-{uuid4().hex}@example.com", roles=["uponai_admin"])
    resp = await client.get("/api/admin/ping", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    assert resp.json() == {"role": "uponai_admin", "ok": True}


async def test_admin_endpoint_denies_tenant_user(client, make_jwt, db_session):
    sub = f"auth0|{uuid4().hex}"
    tenant_id = await _seed_tenant(db_session, "denied-tenant")
    await _seed_user(
        db_session,
        external_id=sub,
        email="tenant@example.com",
        role="tenant_user",
        tenant_id=tenant_id,
    )
    token = make_jwt(sub=sub, roles=["tenant_user"], tenant_id=str(tenant_id))
    resp = await client.get("/api/admin/ping", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 403
    assert "uponai_admin" in resp.json()["detail"]


# ----- first-login auto-create policy -----------------------------------------


async def test_first_login_creates_admin_user_row(client, make_jwt, db_session):
    sub = f"auth0|{uuid4().hex}"
    email = f"new-admin-{uuid4().hex}@uponai.com"
    token = make_jwt(sub=sub, email=email, name="New Admin", roles=["uponai_admin"])

    resp = await client.get("/api/me", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["email"] == email
    assert body["role"] == "uponai_admin"
    assert body["tenant_id"] is None
    assert body["last_login_at"] is not None

    user = await _fetch_user(db_session, sub)
    assert user is not None
    assert user.role == "uponai_admin"
    assert user.tenant_id is None
    assert user.email == email


async def test_first_login_tenant_user_blocked_in_phase_1_2(client, make_jwt, db_session):
    sub = f"auth0|{uuid4().hex}"
    tenant_id = await _seed_tenant(db_session, "phase12-blocked")
    token = make_jwt(sub=sub, roles=["tenant_user"], tenant_id=str(tenant_id))

    resp = await client.get("/api/me", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 403
    assert "not provisioned" in resp.json()["detail"].lower()

    user = await _fetch_user(db_session, sub)
    assert user is None


async def test_role_sync_from_jwt(client, make_jwt, db_session):
    sub = f"auth0|{uuid4().hex}"
    tenant_id = await _seed_tenant(db_session, "role-sync")
    await _seed_user(
        db_session,
        external_id=sub,
        email="syncme@example.com",
        role="tenant_user",
        tenant_id=tenant_id,
    )

    # JWT now claims uponai_admin; expect role + tenant_id to update.
    token = make_jwt(sub=sub, email="syncme@example.com", roles=["uponai_admin"])
    resp = await client.get("/api/me", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200

    db_session.expire_all()
    user = await _fetch_user(db_session, sub)
    assert user is not None
    assert user.role == "uponai_admin"
    assert user.tenant_id is None


async def test_tenant_user_without_tenant_id_claim_403(client, make_jwt):
    sub = f"auth0|{uuid4().hex}"
    token = make_jwt(sub=sub, roles=["tenant_user"], tenant_id=None)
    resp = await client.get("/api/me", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 403
    assert "tenant_id" in resp.json()["detail"].lower()


# ----- tenant context lifecycle ----------------------------------------------


def _build_probe_app(db_session: AsyncSession) -> FastAPI:
    """Local FastAPI instance with a probe route that returns the live value of
    current_tenant_id_var at the moment the route runs. Kept inside the test
    file so no test-only path leaks into the production app."""
    probe = FastAPI()

    async def _override_get_session() -> AsyncIterator[AsyncSession]:
        yield db_session

    probe.dependency_overrides[get_session] = _override_get_session

    @probe.get("/whoami-tenant")
    async def whoami_tenant(
        _user: User = Depends(get_current_user),  # noqa: B008
    ) -> dict:
        tid = current_tenant_id_var.get()
        return {"tenant_id": str(tid) if tid is not None else None}

    return probe


async def test_tenant_context_populated_during_request(make_jwt, db_session):
    """Direct probe: a route mounted on a local FastAPI app reads
    current_tenant_id_var.get() inside the request and returns it. Confirms
    the dep populated the ContextVar before yielding control to the route."""
    sub = f"auth0|{uuid4().hex}"
    tenant_id = await _seed_tenant(db_session, "ctx-populate")
    await _seed_user(
        db_session,
        external_id=sub,
        email="ctx@example.com",
        role="tenant_user",
        tenant_id=tenant_id,
    )
    token = make_jwt(sub=sub, roles=["tenant_user"], tenant_id=str(tenant_id))

    probe = _build_probe_app(db_session)
    transport = ASGITransport(app=probe)
    async with AsyncClient(transport=transport, base_url="http://probe") as probe_client:
        resp = await probe_client.get(
            "/whoami-tenant", headers={"Authorization": f"Bearer {token}"}
        )
    assert resp.status_code == 200
    assert resp.json() == {"tenant_id": str(tenant_id)}


async def test_tenant_context_reset_between_requests(client, make_jwt, db_session):
    """Two consecutive requests with different tenant_ids: each sees only its
    own context, and the ContextVar is None outside any request."""
    # Sanity: outside any request, the ContextVar should be unset.
    assert current_tenant_id_var.get() is None

    # Pre-seed two tenants and one tenant_user per tenant.
    tenant_a = await _seed_tenant(db_session, "ctx-reset-a")
    tenant_b = await _seed_tenant(db_session, "ctx-reset-b")
    sub_a = f"auth0|{uuid4().hex}"
    sub_b = f"auth0|{uuid4().hex}"
    await _seed_user(
        db_session,
        external_id=sub_a,
        email="a@example.com",
        role="tenant_user",
        tenant_id=tenant_a,
    )
    await _seed_user(
        db_session,
        external_id=sub_b,
        email="b@example.com",
        role="tenant_user",
        tenant_id=tenant_b,
    )

    token_a = make_jwt(sub=sub_a, roles=["tenant_user"], tenant_id=str(tenant_a))
    resp_a = await client.get("/api/me", headers={"Authorization": f"Bearer {token_a}"})
    assert resp_a.status_code == 200
    assert resp_a.json()["tenant_id"] == str(tenant_a)

    # Between requests the context must be reset.
    assert current_tenant_id_var.get() is None

    token_b = make_jwt(sub=sub_b, roles=["tenant_user"], tenant_id=str(tenant_b))
    resp_b = await client.get("/api/me", headers={"Authorization": f"Bearer {token_b}"})
    assert resp_b.status_code == 200
    assert resp_b.json()["tenant_id"] == str(tenant_b)

    assert current_tenant_id_var.get() is None
