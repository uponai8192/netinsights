"""FastAPI dependencies for Auth0-backed authentication and authorization.

Flow:
- verify_jwt extracts and validates the bearer token, returning AuthClaims.
- get_current_user resolves (or auto-creates an admin) the matching User row,
  populates current_tenant_id_var, and resets it on teardown.
- require_role(role) is a dependency factory for role-gated endpoints.

Phase 1.2 policy: only uponai_admin users are auto-created on first login.
tenant_user accounts must arrive via the Phase 1.3 invite flow.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from uuid import UUID

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.jwt_validator import AuthClaims, JWTValidationError, validate_token
from app.db.session import get_session
from app.db.tenant_context import current_tenant_id_var, impersonation_active_var
from app.models.tenant import Tenant
from app.models.user import User


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def _forbidden(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)


async def verify_jwt(authorization: str | None = Header(default=None)) -> AuthClaims:
    if not authorization:
        raise _unauthorized("missing authorization header")
    parts = authorization.split()
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1]:
        raise _unauthorized("malformed authorization header")
    try:
        return validate_token(parts[1])
    except JWTValidationError as e:
        raise _unauthorized(str(e)) from e


def _pick_effective_role(roles: tuple[str, ...]) -> str | None:
    if "uponai_admin" in roles:
        return "uponai_admin"
    if "tenant_user" in roles:
        return "tenant_user"
    return None


async def _resolve_or_create_user(
    claims: AuthClaims,
    session: AsyncSession,
) -> tuple[User, UUID | None]:
    effective_role = _pick_effective_role(claims.roles)
    if effective_role is None:
        raise _forbidden("no role assigned in identity provider")

    if effective_role == "tenant_user":
        if not claims.tenant_id_str:
            raise _forbidden("tenant_user without tenant_id claim")
        try:
            tenant_id: UUID | None = UUID(claims.tenant_id_str)
        except ValueError as e:
            raise _forbidden("tenant_id claim is not a valid UUID") from e
    else:
        tenant_id = None

    # external_id is globally unique; lookup precedes tenant context, so we
    # explicitly opt out of tenant scoping here.
    existing = await session.scalar(
        select(User)
        .where(User.external_id == claims.sub)
        .execution_options(skip_tenant_scoping=True)
    )

    if existing is None:
        if effective_role != "uponai_admin":
            raise _forbidden("user not provisioned")
        if not claims.email:
            raise _forbidden("identity provider did not supply an email")
        new_user = User(
            external_id=claims.sub,
            email=claims.email.lower(),
            name=claims.name or claims.email,
            role="uponai_admin",
            tenant_id=None,
        )
        session.add(new_user)
        await session.flush()
        return new_user, None

    if existing.role != effective_role or existing.tenant_id != tenant_id:
        # TODO(Phase 2): we update only the User row. Rows the user previously
        # created (domain_mappings.created_by_user_id, etc.) keep their
        # original tenant_id, which is correct for audit but means a
        # tenant_user promoted to uponai_admin still has historical FKs
        # pointing into the tenant they no longer belong to. If admins ever
        # need a "transfer ownership" or "scrub history" flow, design it then.
        existing.role = effective_role
        existing.tenant_id = tenant_id
        await session.flush()

    return existing, tenant_id


async def _resolve_impersonation_target(
    raw_header: str,
    user: User,
    session: AsyncSession,
) -> UUID:
    """Validate an X-Acting-Tenant header and return the target tenant id.

    Security invariants (load-bearing for Phase 1.7):

    1. Only uponai_admin may impersonate. A tenant_user sending the header
       is a privilege-escalation attempt — surface a hard 403 with a
       distinct detail so it's grepable in audit grep later.
    2. The target tenant must exist, not be soft-deleted, and have
       status='active'. Suspended / archived tenants are off-limits even
       to admins (their data is frozen by policy).
    3. The lookup runs cross-tenant (skip_tenant_scoping=True) because
       current_tenant_id_var is still unset at this point in the request
       lifecycle — the auth flow is precisely the seam where we decide
       what to set it to.
    """
    if user.role != "uponai_admin":
        raise _forbidden("only uponai_admin may impersonate a tenant")

    try:
        target_id = UUID(raw_header)
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="X-Acting-Tenant must be a valid UUID",
        ) from e

    tenant = await session.scalar(
        select(Tenant).where(Tenant.id == target_id).execution_options(skip_tenant_scoping=True)
    )
    if tenant is None or tenant.deleted_at is not None:
        # Same shape for both "doesn't exist" and "soft-deleted" so an
        # admin probing tenant IDs can't distinguish never-existed from
        # was-deleted. Tenant IDs are UUIDs, so this is mostly belt-and-
        # suspenders, but matches the general "don't leak existence" rule.
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"tenant {target_id} not found or not impersonatable",
        )
    if tenant.status != "active":
        raise _forbidden(f"tenant {target_id} is {tenant.status!r} and cannot be impersonated")
    return target_id


async def get_current_user(
    claims: AuthClaims = Depends(verify_jwt),
    session: AsyncSession = Depends(get_session),
    x_acting_tenant: str | None = Header(default=None, alias="X-Acting-Tenant"),
) -> AsyncIterator[User]:
    user, tenant_id = await _resolve_or_create_user(claims, session)
    await session.commit()

    # Phase 1.7 — X-Acting-Tenant overrides the auth-time tenant context
    # for uponai_admin callers. We honor an empty string the same as
    # "header absent" so a stale frontend that clears its banner state
    # by sending '' doesn't trigger a 400.
    impersonating = False
    if x_acting_tenant:
        tenant_id = await _resolve_impersonation_target(x_acting_tenant, user, session)
        impersonating = True

    tenant_token = current_tenant_id_var.set(tenant_id)
    imp_token = impersonation_active_var.set(impersonating)
    try:
        yield user
    finally:
        impersonation_active_var.reset(imp_token)
        current_tenant_id_var.reset(tenant_token)


def require_role(role: str) -> Callable[[User], Awaitable[User]]:
    async def _check(user: User = Depends(get_current_user)) -> User:
        if user.role == role:
            return user
        # Phase 1.7 — uponai_admin gains tenant_user route access ONLY
        # while impersonating. The real role stays 'uponai_admin' in
        # user.role and in every audit row, and require_role('uponai_admin')
        # is unaffected (admin always passes admin gates). Without the
        # impersonation context active, admin still 403s on tenant-scoped
        # routes (today's behavior preserved as the safety default).
        if role == "tenant_user" and user.role == "uponai_admin" and impersonation_active_var.get():
            return user
        raise _forbidden(f"role '{role}' required")

    return _check
