"""User model — login account, linked to Auth0/Clerk via external_id."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    String,
)
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import IdMixin, SoftDeleteMixin, TenantMixin, TimestampMixin

USER_ROLE_ENUM = Enum(
    "uponai_admin",
    "tenant_user",
    name="user_role",
    native_enum=True,
    create_type=False,
)


class User(IdMixin, TimestampMixin, SoftDeleteMixin, TenantMixin, Base):
    __tablename__ = "users"

    # Override TenantMixin.tenant_id: NULL allowed for uponai_admin users.
    tenant_id: Mapped[UUID | None] = mapped_column(  # type: ignore[assignment]
        PgUUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )

    external_id: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    email: Mapped[str] = mapped_column(String, nullable=False)
    name: Mapped[str] = mapped_column(String, nullable=False)
    role: Mapped[str] = mapped_column(USER_ROLE_ENUM, nullable=False)
    last_login_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    # Functional unique index ux_users_email_lower on lower(email) is created
    # in revision 001_init_tenancy (cannot be expressed cleanly inline here).
    __table_args__ = (
        CheckConstraint(
            "(role = 'uponai_admin' AND tenant_id IS NULL) "
            "OR (role = 'tenant_user' AND tenant_id IS NOT NULL)",
            name="role_tenant_consistency",
        ),
    )
