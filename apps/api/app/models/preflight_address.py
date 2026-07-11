"""PreflightAddress model — captured E911 / location address record.

Scope discriminator:
  - ``scope='domain'`` + ``source_user_id IS NULL`` + ``is_domain_default=True`` →
    the single domain-default address.
  - ``scope='user'`` + ``source_user_id='<id>'`` → per-user override.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, String, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import IdMixin, TenantMixin, TimestampMixin


class PreflightAddress(IdMixin, TimestampMixin, TenantMixin, Base):
    __tablename__ = "preflight_address"

    tenant_id: Mapped[UUID] = mapped_column(  # type: ignore[assignment]
        PgUUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    preflight_run_id: Mapped[UUID] = mapped_column(
        PgUUID(as_uuid=True),
        ForeignKey("preflight_runs.id", ondelete="CASCADE"),
        nullable=False,
    )
    preflight_domain_id: Mapped[UUID] = mapped_column(
        PgUUID(as_uuid=True),
        ForeignKey("preflight_domain.id", ondelete="CASCADE"),
        nullable=False,
    )

    # NetSapiens identity
    source_emergency_address_id: Mapped[str] = mapped_column(String, nullable=False)

    # Scope
    scope: Mapped[str] = mapped_column(String, nullable=False)
    source_user_id: Mapped[str | None] = mapped_column(String, nullable=True)
    is_domain_default: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )

    # Structured address fields
    address_name: Mapped[str | None] = mapped_column(String, nullable=True)
    caller_name: Mapped[str | None] = mapped_column(String, nullable=True)
    address_line_1: Mapped[str | None] = mapped_column(String, nullable=True)
    address_line_2: Mapped[str | None] = mapped_column(String, nullable=True)
    address_city: Mapped[str | None] = mapped_column(String, nullable=True)
    address_state_province_abbreviation: Mapped[str | None] = mapped_column(String, nullable=True)
    address_postal_code: Mapped[str | None] = mapped_column(String, nullable=True)
    address_country_abbreviation: Mapped[str | None] = mapped_column(String, nullable=True)
    address_location_description: Mapped[str | None] = mapped_column(String, nullable=True)

    # Telco + E911
    carrier: Mapped[str | None] = mapped_column(String, nullable=True)
    ip_address_public: Mapped[str | None] = mapped_column(String, nullable=True)
    address_formatted_pidflo: Mapped[str | None] = mapped_column(Text, nullable=True)
    address_formatted_pretty: Mapped[str | None] = mapped_column(String, nullable=True)

    # Audit trail
    raw_response: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    __table_args__ = (
        CheckConstraint("scope IN ('domain', 'user')", name="preflight_address_scope_check"),
    )
