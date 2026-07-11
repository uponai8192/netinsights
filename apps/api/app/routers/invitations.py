"""Admin-only invitation endpoints.

POST   /admin/invitations             — mint a single-use signup token
GET    /admin/invitations             — list every invitation (admin sees all)
POST   /admin/invitations/{id}/revoke — revoke a pending invitation

The invitation table is not TenantMixin, so list/lookup queries pass through
the tenant-scoping listener untouched — exactly what we want for a global
admin view.

The raw token is returned only from POST (alongside the signup URL); only its
SHA-256 hex is stored. Subsequent reads return ``token=None`` and
``signup_url=None``.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime
from uuid import UUID

import structlog
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import require_role
from app.config import settings
from app.db.session import get_session
from app.models.invitation import Invitation
from app.models.user import User
from app.services import audit

router = APIRouter(prefix="/api/admin/invitations", tags=["admin", "invitations"])

log = structlog.get_logger(__name__)


class CreateInvitationRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    tenant_name: str = Field(min_length=1, max_length=120)

    @field_validator("email")
    @classmethod
    def _validate_email(cls, v: str) -> str:
        # Light-touch shape check — Auth0 will reject anything genuinely
        # malformed when create_user runs. We just need a non-trivial format
        # so a typo doesn't trip up our own SHA hashing / URL building.
        v = v.strip()
        if "@" not in v or v.startswith("@") or v.endswith("@"):
            raise ValueError("invalid email format")
        return v


class InvitationResponse(BaseModel):
    id: UUID
    email: str
    tenant_name: str
    status: str
    expires_at: datetime
    accepted_at: datetime | None
    created_at: datetime
    inviter_user_id: UUID
    token: str | None = None
    signup_url: str | None = None


def _hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _signup_url(raw_token: str) -> str:
    return f"{settings.signup_base_url}/signup?token={raw_token}"


def _client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def _user_agent(request: Request) -> str | None:
    return request.headers.get("user-agent")


@router.post(
    "",
    response_model=InvitationResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_invitation(
    body: CreateInvitationRequest,
    request: Request,
    admin: User = Depends(require_role("uponai_admin")),
    session: AsyncSession = Depends(get_session),
) -> InvitationResponse:
    normalized_email = body.email.lower()
    raw_token = secrets.token_urlsafe(32)
    token_hash = _hash_token(raw_token)

    invitation = Invitation(
        email=normalized_email,
        tenant_name=body.tenant_name,
        inviter_user_id=admin.id,
        token_hash=token_hash,
    )
    session.add(invitation)
    await session.flush()

    await audit.record(
        session,
        action="invitation.created",
        actor_user_id=admin.id,
        actor_role="uponai_admin",
        tenant_id=None,
        target_type="invitation",
        target_id=invitation.id,
        extra={"email": normalized_email, "tenant_name": body.tenant_name},
        ip=_client_ip(request),
        user_agent=_user_agent(request),
    )
    await session.commit()
    await session.refresh(invitation)

    signup_url = _signup_url(raw_token)
    # Mock-email fallback: print the URL so the dev can copy it from terminal.
    log.info(
        "invitation.signup_url",
        email=normalized_email,
        tenant_name=body.tenant_name,
        url=signup_url,
    )

    return InvitationResponse(
        id=invitation.id,
        email=invitation.email,
        tenant_name=invitation.tenant_name,
        status=invitation.status,
        expires_at=invitation.expires_at,
        accepted_at=invitation.accepted_at,
        created_at=invitation.created_at,
        inviter_user_id=invitation.inviter_user_id,
        token=raw_token,
        signup_url=signup_url,
    )


@router.get("", response_model=list[InvitationResponse])
async def list_invitations(
    _admin: User = Depends(require_role("uponai_admin")),
    session: AsyncSession = Depends(get_session),
) -> list[InvitationResponse]:
    result = await session.scalars(select(Invitation).order_by(Invitation.created_at.desc()))
    return [
        InvitationResponse(
            id=inv.id,
            email=inv.email,
            tenant_name=inv.tenant_name,
            status=inv.status,
            expires_at=inv.expires_at,
            accepted_at=inv.accepted_at,
            created_at=inv.created_at,
            inviter_user_id=inv.inviter_user_id,
            token=None,
            signup_url=None,
        )
        for inv in result
    ]


@router.post(
    "/{invitation_id}/revoke",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def revoke_invitation(
    invitation_id: UUID,
    request: Request,
    admin: User = Depends(require_role("uponai_admin")),
    session: AsyncSession = Depends(get_session),
) -> None:
    invitation = await session.get(Invitation, invitation_id)
    if invitation is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "invitation not found")
    if invitation.status != "pending":
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"invitation cannot be revoked from status '{invitation.status}'",
        )

    previous_status = invitation.status
    invitation.status = "revoked"
    await session.flush()

    await audit.record(
        session,
        action="invitation.revoked",
        actor_user_id=admin.id,
        actor_role="uponai_admin",
        tenant_id=None,
        target_type="invitation",
        target_id=invitation.id,
        before={"status": previous_status},
        after={"status": "revoked"},
        ip=_client_ip(request),
        user_agent=_user_agent(request),
    )
    await session.commit()
