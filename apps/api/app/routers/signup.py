"""Public signup endpoints — no JWT required.

These endpoints predate the user's Auth0 identity. The single-use signup token
embedded in the URL is the only authentication.

Token validation always responds with the same 404 message regardless of why
the invitation is unusable (never existed, expired, accepted, revoked) so an
attacker probing tokens cannot enumerate state. 256-bit ``token_urlsafe(32)``
tokens are computationally infeasible to guess, so no rate limiting in 1.3.

POST /signup/{token} runs the full provisioning sequence:

    1. Create Auth0 user (rollback target if anything below fails)
    2. Assign tenant_user role in Auth0
    3. Insert tenants row (SAVEPOINT-wrapped, retried with uuid suffix on slug collision)
    4. Set Auth0 app_metadata.tenant_id to the new tenant UUID
    5. Insert users row with external_id = Auth0 user_id
    6. Mark invitation accepted
    7. Write audit rows (tenant.created, user.signed_up, invitation.accepted)
    8. Commit DB transaction

Any exception in steps 2-8 triggers a DB rollback and a best-effort
``delete_user(auth0_user_id)``. If the rollback delete itself fails the
orphaned Auth0 user_id is logged at ERROR level for manual cleanup.
"""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import UTC, datetime
from uuid import UUID, uuid4

import structlog
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.management_api import (
    ManagementApiError,
    assign_role_to_user,
    create_user,
    delete_user,
    set_user_app_metadata,
)
from app.db.session import get_session
from app.models.invitation import Invitation
from app.models.tenant import Tenant
from app.models.user import User
from app.services import audit

router = APIRouter(prefix="/api/signup", tags=["signup"])

log = structlog.get_logger(__name__)
# Plain stdlib logger for the rollback-failure path so the message escapes
# even if structlog is misconfigured in the worker that hits this branch.
_stdlib_log = logging.getLogger(__name__)


_INVITATION_NOT_FOUND = "invitation not found or expired"


def _hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def _user_agent(request: Request) -> str | None:
    return request.headers.get("user-agent")


def _sanitize_slug(name: str) -> str | None:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return s[:60] if s else None


async def _insert_tenant_with_slug_retry(session: AsyncSession, name: str) -> Tenant:
    """Try a clean slug, fall back to a uuid-suffixed slug on collision.

    Each attempt is wrapped in a SAVEPOINT so an ``IntegrityError`` (unique
    violation on ``tenants.slug``) does not poison the outer transaction.
    """
    base = _sanitize_slug(name)
    if base is None:
        candidates = (f"tenant-{uuid4().hex[:8]}",)
    else:
        candidates = (base, f"{base}-{uuid4().hex[:8]}")

    for slug in candidates:
        try:
            async with session.begin_nested():
                tenant = Tenant(name=name, slug=slug)
                session.add(tenant)
                await session.flush()
            return tenant
        except IntegrityError:
            continue

    raise RuntimeError("could not allocate unique tenant slug after retries")


async def _load_pending_invitation(session: AsyncSession, token: str) -> Invitation:
    token_hash = _hash_token(token)
    inv = await session.scalar(select(Invitation).where(Invitation.token_hash == token_hash))
    if inv is None or inv.status != "pending" or inv.expires_at <= datetime.now(UTC):
        raise HTTPException(status.HTTP_404_NOT_FOUND, _INVITATION_NOT_FOUND)
    return inv


class SignupInvitationDetails(BaseModel):
    email: str
    tenant_name: str
    expires_at: datetime


class SignupRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=8, max_length=128)


class SignupResponse(BaseModel):
    tenant_id: UUID
    user_id: UUID
    message: str


@router.get("/{token}", response_model=SignupInvitationDetails)
async def get_signup_details(
    token: str,
    session: AsyncSession = Depends(get_session),
) -> SignupInvitationDetails:
    inv = await _load_pending_invitation(session, token)
    return SignupInvitationDetails(
        email=inv.email,
        tenant_name=inv.tenant_name,
        expires_at=inv.expires_at,
    )


@router.post(
    "/{token}",
    response_model=SignupResponse,
    status_code=status.HTTP_201_CREATED,
)
async def accept_signup(
    token: str,
    body: SignupRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> SignupResponse:
    inv = await _load_pending_invitation(session, token)
    # Snapshot the fields we need for logging *before* any rollback: after a
    # rollback the ORM expires loaded attributes, and re-reading them would
    # trigger a fresh SELECT that may collide with the broken transaction.
    invitation_id_snap = inv.id
    invitation_email_snap = inv.email
    invitation_tenant_name_snap = inv.tenant_name

    # Step 1: create Auth0 user. If this fails, nothing else has run; the
    # invitation is still pending and the operator can retry safely.
    try:
        auth0_user = create_user(
            email=invitation_email_snap,
            password=body.password,
            name=body.name,
        )
    except ManagementApiError as e:
        log.warning(
            "signup.auth0_create_failed",
            invitation_id=str(invitation_id_snap),
            email=invitation_email_snap,
            error=str(e),
        )
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            f"could not create Auth0 user: {e}",
        ) from e

    auth0_user_id = auth0_user["user_id"]
    ip = _client_ip(request)
    ua = _user_agent(request)

    try:
        # Step 2: role assignment in Auth0.
        assign_role_to_user(auth0_user_id, "tenant_user")

        # Step 3: tenant row (flush to get the UUID).
        tenant = await _insert_tenant_with_slug_retry(session, invitation_tenant_name_snap)

        # Step 4: Auth0 app_metadata so future JWTs carry tenant_id.
        set_user_app_metadata(auth0_user_id, {"tenant_id": str(tenant.id)})

        # Step 5: our DB user row, linked to the Auth0 identity.
        user = User(
            external_id=auth0_user_id,
            email=invitation_email_snap.lower(),
            name=body.name,
            role="tenant_user",
            tenant_id=tenant.id,
        )
        session.add(user)
        await session.flush()

        # Step 6: mark invitation accepted.
        inv.status = "accepted"
        inv.accepted_at = datetime.now(UTC)
        inv.accepted_by_user_id = user.id

        # Step 7: audit rows. Forensic fields populated on every entry.
        await audit.record(
            session,
            action="tenant.created",
            actor_user_id=user.id,
            actor_role="tenant_user",
            tenant_id=tenant.id,
            target_type="tenant",
            target_id=tenant.id,
            after={"name": tenant.name, "slug": tenant.slug},
            ip=ip,
            user_agent=ua,
        )
        await audit.record(
            session,
            action="user.signed_up",
            actor_user_id=user.id,
            actor_role="tenant_user",
            tenant_id=tenant.id,
            target_type="user",
            target_id=user.id,
            after={"email": user.email, "external_id": user.external_id},
            ip=ip,
            user_agent=ua,
        )
        await audit.record(
            session,
            action="invitation.accepted",
            actor_user_id=user.id,
            actor_role="tenant_user",
            tenant_id=tenant.id,
            target_type="invitation",
            target_id=invitation_id_snap,
            extra={
                "email": invitation_email_snap,
                "tenant_name": invitation_tenant_name_snap,
            },
            ip=ip,
            user_agent=ua,
        )

        # Step 8: commit. Past this line, all the DB side effects are durable
        # and there's nothing more that could fail; no further Auth0 calls.
        await session.commit()

        return SignupResponse(
            tenant_id=tenant.id,
            user_id=user.id,
            message="Signup complete, please log in",
        )

    except HTTPException:
        # We don't raise HTTPException ourselves inside this try block, but
        # leave the branch for clarity if a future contributor adds one.
        raise
    except Exception as exc:
        await session.rollback()
        try:
            delete_user(auth0_user_id)
        except ManagementApiError as rollback_err:
            _stdlib_log.error(
                "signup.auth0_rollback_failed user_id=%s err=%s; "
                "delete this user manually in Auth0",
                auth0_user_id,
                rollback_err,
            )
        log.error(
            "signup.failed",
            invitation_id=str(invitation_id_snap),
            email=invitation_email_snap,
            auth0_user_id=auth0_user_id,
            error=str(exc),
        )
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "signup failed; please contact support",
        ) from exc
