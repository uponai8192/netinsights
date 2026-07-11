"""PreflightTimeFrame model — captured time-frame definition.

Phase 2-ii.5 schema. Columns align with the real NetSapiens v2
list-endpoint shape (``/domains/{d}/timeframes``):

  - ``timeframe_name`` is the human-readable identifier (kebab name:
    ``timeframe-name``). Renamed from the obsolete Phase 2-ii
    ``time_frame`` column.
  - ``timeframe_type`` is the discriminator: ``always`` (no nested
    schedule data) or ``days-of-week`` (per-day begin/end windows
    captured in ``preflight_time_frame_days_of_week``).
  - ``end_on`` is the one inconsistently-cased field on this entity
    (underscored in the API where every sibling is kebab-case). See
    HANDOFF.md "Inconsistent casing on a single field."
"""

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


class PreflightTimeFrame(IdMixin, TimestampMixin, TenantMixin, Base):
    __tablename__ = "preflight_time_frame"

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
    timeframe_name: Mapped[str] = mapped_column(String, nullable=False)
    timeframe_type: Mapped[str | None] = mapped_column(String, nullable=True)
    timeframe_id: Mapped[str | None] = mapped_column(String, nullable=True)
    user: Mapped[str | None] = mapped_column(String, nullable=True)
    end_on: Mapped[str | None] = mapped_column(String, nullable=True)

    raw_response: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
