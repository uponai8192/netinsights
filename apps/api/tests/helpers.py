"""Shared seeding helpers for the test suite.

Lifted from per-file duplications across the route and service test files.
Two helper shapes:

- Service-test helpers (no commit, returns UUID only): seed_tenant,
  seed_admin_user. Use these when the test exercises a service-layer
  function directly via the db_session fixture — the fixture's
  outer-transaction-rollback isolation cleans up automatically.

- Route-test helpers (commits the seeded rows, returns UUID + JWT):
  seed_tenant_user, seed_admin_user_with_jwt. Use these when the test
  hits an HTTP endpoint via the client fixture — the route handler
  opens its own session, so the seed must be committed for the route
  to see it.
"""

from __future__ import annotations

from uuid import UUID, uuid4

from sqlalchemy import text


async def seed_tenant(
    db_session,
    slug: str,
    *,
    default_user_password: str | None = None,
) -> UUID:
    """Insert a tenant row. Returns the tenant id.

    When default_user_password is None, the column's server-default
    ('Welcome1' per migration 007) applies.
    """
    tid = uuid4()
    if default_user_password is None:
        await db_session.execute(
            text("INSERT INTO tenants (id, name, slug) VALUES (:id, :name, :slug)"),
            {"id": tid, "name": slug.title(), "slug": slug},
        )
    else:
        await db_session.execute(
            text(
                "INSERT INTO tenants (id, name, slug, default_user_password) "
                "VALUES (:id, :name, :slug, :pw)"
            ),
            {
                "id": tid,
                "name": slug.title(),
                "slug": slug,
                "pw": default_user_password,
            },
        )
    return tid


async def seed_admin_user(db_session) -> UUID:
    """Insert an uponai_admin user. Returns the user id.

    Service-test variant: no commit, no JWT. Use when you need a valid
    actor_user_id for audit_log FK satisfaction.
    """
    uid = uuid4()
    await db_session.execute(
        text(
            """
            INSERT INTO users (id, external_id, email, name, role, tenant_id)
            VALUES (:id, :ext, :email, :name, 'uponai_admin', NULL)
            """
        ),
        {
            "id": uid,
            "ext": f"auth0|{uuid4().hex}",
            "email": f"{uuid4().hex[:8]}@uponai.com",
            "name": "Admin",
        },
    )
    return uid


async def seed_tenant_user(
    db_session,
    make_jwt,
    slug: str | None = None,
) -> tuple[UUID, UUID, str]:
    """Seed a tenant + tenant_user, commit, mint a tenant_user JWT.

    Returns (tenant_id, user_id, jwt). Route-test variant: commits so
    the route handler's separate session sees the seeded rows.
    """
    slug = slug or f"tenant-{uuid4().hex[:8]}"
    tid = await seed_tenant(db_session, slug)
    external_id = f"auth0|{uuid4().hex}"
    uid = uuid4()
    email = f"{slug}@example.com"
    await db_session.execute(
        text(
            """
            INSERT INTO users (id, external_id, email, name, role, tenant_id)
            VALUES (:id, :ext, :email, :name, 'tenant_user', :tid)
            """
        ),
        {
            "id": uid,
            "ext": external_id,
            "email": email,
            "name": "Tenant User",
            "tid": tid,
        },
    )
    await db_session.commit()
    token = make_jwt(sub=external_id, email=email, roles=["tenant_user"], tenant_id=str(tid))
    return tid, uid, token


async def seed_admin_user_with_jwt(
    db_session,
    make_jwt,
) -> tuple[UUID, str]:
    """Insert an uponai_admin user, commit, mint an admin JWT.

    Returns (user_id, jwt). Route-test variant.
    """
    external_id = f"auth0|{uuid4().hex}"
    uid = uuid4()
    email = f"admin-{uuid4().hex[:8]}@uponai.com"
    await db_session.execute(
        text(
            """
            INSERT INTO users (id, external_id, email, name, role, tenant_id)
            VALUES (:id, :ext, :email, :name, 'uponai_admin', NULL)
            """
        ),
        {"id": uid, "ext": external_id, "email": email, "name": "Admin"},
    )
    await db_session.commit()
    token = make_jwt(sub=external_id, email=email, roles=["uponai_admin"])
    return uid, token
