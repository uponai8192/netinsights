"""Invitation model — admin-sent email invite to create a tenant + user."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, Enum, ForeignKey, Index, String, text
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import IdMixin, TimestampMixin

INVITATION_STATUS_ENUM = Enum(
    "pending",
    "accepted",
    "expired",
    "revoked",
    name="invitation_status",
    native_enum=True,
    create_type=False,
)


class Invitation(IdMixin, TimestampMixin, Base):
    __tablename__ = "invitations"

    email: Mapped[str] = mapped_column(String, nullable=False)
    tenant_name: Mapped[str] = mapped_column(String, nullable=False)
    inviter_user_id: Mapped[UUID] = mapped_column(
        PgUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    token_hash: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    status: Mapped[str] = mapped_column(
        INVITATION_STATUS_ENUM,
        nullable=False,
        server_default=text("'pending'"),
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now() + interval '7 days'"),
    )
    accepted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    accepted_by_user_id: Mapped[UUID | None] = mapped_column(
        PgUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
    )

    __table_args__ = (
        Index("ix_invitations_email", "email"),
        Index("ix_invitations_status", "status"),
        Index("ix_invitations_expires_at", "expires_at"),
    )
