"""Current-user endpoint. Authenticated; returns the caller's profile."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import get_current_user
from app.db.session import get_session
from app.models.user import User

router = APIRouter(prefix="/api", tags=["me"])


class MeResponse(BaseModel):
    id: UUID
    email: str
    name: str
    role: str
    tenant_id: UUID | None
    last_login_at: datetime | None


@router.get("/me", response_model=MeResponse)
async def me(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> MeResponse:
    user.last_login_at = datetime.now(UTC)
    await session.commit()
    return MeResponse(
        id=user.id,
        email=user.email,
        name=user.name,
        role=user.role,
        tenant_id=user.tenant_id,
        last_login_at=user.last_login_at,
    )
