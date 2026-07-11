"""DomainMapping model — source domain to destination domain configuration."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Enum,
    ForeignKey,
    String,
)
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import IdMixin, SoftDeleteMixin, TenantMixin, TimestampMixin

POSTSCRIPT_STRATEGY_ENUM = Enum(
    "keep",
    "override",
    name="postscript_strategy",
    native_enum=True,
    create_type=False,
)


class DomainMapping(IdMixin, TimestampMixin, SoftDeleteMixin, TenantMixin, Base):
    __tablename__ = "domain_mappings"

    # Override TenantMixin: ON DELETE CASCADE per DATA_MODEL.md § 2.5
    tenant_id: Mapped[UUID] = mapped_column(  # type: ignore[assignment]
        PgUUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    source_domain: Mapped[str] = mapped_column(String, nullable=False)
    destination_domain: Mapped[str] = mapped_column(String, nullable=False)
    same_domain_name: Mapped[bool] = mapped_column(Boolean, nullable=False)
    postscript_strategy: Mapped[str] = mapped_column(
        POSTSCRIPT_STRATEGY_ENUM,
        nullable=False,
    )
    source_postscript: Mapped[str | None] = mapped_column(String, nullable=True)
    destination_postscript: Mapped[str | None] = mapped_column(String, nullable=True)
    notes: Mapped[str | None] = mapped_column(String, nullable=True)
    # Credential FKs — added in migration 010 (Phase 2-i). Nullable for
    # backward compat with existing mappings; preflight enforces
    # source_credential_id IS NOT NULL at request time.
    source_credential_id: Mapped[UUID | None] = mapped_column(
        PgUUID(as_uuid=True),
        ForeignKey("platform_credentials.id", ondelete="RESTRICT"),
        nullable=True,
    )
    destination_credential_id: Mapped[UUID | None] = mapped_column(
        PgUUID(as_uuid=True),
        ForeignKey("platform_credentials.id", ondelete="RESTRICT"),
        nullable=True,
    )
    created_by_user_id: Mapped[UUID] = mapped_column(
        PgUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )

    # Partial unique index ux_domain_mappings_tenant_source on
    # (tenant_id, source_domain) WHERE deleted_at IS NULL is created in
    # revision 002 (cannot express partial-WHERE indexes inline cleanly).
    __table_args__ = (
        CheckConstraint(
            "postscript_strategy <> 'override' OR destination_postscript IS NOT NULL",
            name="postscript_override_requires_destination",
        ),
    )
