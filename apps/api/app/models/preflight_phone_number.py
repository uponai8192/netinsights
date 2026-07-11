"""PreflightPhoneNumber model — captured DID owned by the source domain."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import IdMixin, TenantMixin, TimestampMixin


class PreflightPhoneNumber(IdMixin, TimestampMixin, TenantMixin, Base):
    __tablename__ = "preflight_phone_number"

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

    source_domain: Mapped[str] = mapped_column(String, nullable=False)
    phonenumber: Mapped[str] = mapped_column(String, nullable=False, index=True)
    dest_user: Mapped[str | None] = mapped_column(String, nullable=True)
    dest_type: Mapped[str | None] = mapped_column(String, nullable=True)
    dial_policy: Mapped[str | None] = mapped_column(String, nullable=True)
    dial_translation: Mapped[str | None] = mapped_column(String, nullable=True)
    dial_rule_application: Mapped[str | None] = mapped_column(String, nullable=True)
    dial_rule_parameter: Mapped[str | None] = mapped_column(String, nullable=True)
    dial_rule_description: Mapped[str | None] = mapped_column(String, nullable=True)
    enable: Mapped[str | None] = mapped_column(String, nullable=True)
    notes: Mapped[str | None] = mapped_column(String, nullable=True)

    raw_response: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
