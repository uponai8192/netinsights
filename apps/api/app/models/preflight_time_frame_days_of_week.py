"""PreflightTimeFrameDaysOfWeek — captured days-of-week schedule row.

Child of preflight_time_frame, one row per entry in the parent's
``timeframe-days-of-week-array``. The 14 day-time-pair columns capture
two windows per day (begin-1/end-1 and begin-2/end-2) across sun..sat;
empty string means "this window unused" in the real API. The 8
recurrence-* columns plus ``timeframe_expiry_datetime`` and
``timeframe_next_observance_datetime`` capture the recurrence
metadata block verbatim.

See HANDOFF.md "Entity-type discriminators" for why this is a
separate table from preflight_time_frame (multi-shape entities
distinguished by ``*-type``).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Integer, String, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import IdMixin, TenantMixin, TimestampMixin


class PreflightTimeFrameDaysOfWeek(IdMixin, TimestampMixin, TenantMixin, Base):
    __tablename__ = "preflight_time_frame_days_of_week"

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
    preflight_time_frame_id: Mapped[UUID] = mapped_column(
        PgUUID(as_uuid=True),
        ForeignKey("preflight_time_frame.id", ondelete="CASCADE"),
        nullable=False,
    )

    source_timeframe_id: Mapped[str | None] = mapped_column(String, nullable=True)
    domain: Mapped[str | None] = mapped_column(String, nullable=True)
    ordinal_order: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # 14 day-time-pair columns (sun..sat x begin-1/end-1/begin-2/end-2)
    timeframe_weekly_sunday_begin_time_1: Mapped[str | None] = mapped_column(String, nullable=True)
    timeframe_weekly_sunday_end_time_1: Mapped[str | None] = mapped_column(String, nullable=True)
    timeframe_weekly_sunday_begin_time_2: Mapped[str | None] = mapped_column(String, nullable=True)
    timeframe_weekly_sunday_end_time_2: Mapped[str | None] = mapped_column(String, nullable=True)
    timeframe_weekly_monday_begin_time_1: Mapped[str | None] = mapped_column(String, nullable=True)
    timeframe_weekly_monday_end_time_1: Mapped[str | None] = mapped_column(String, nullable=True)
    timeframe_weekly_monday_begin_time_2: Mapped[str | None] = mapped_column(String, nullable=True)
    timeframe_weekly_monday_end_time_2: Mapped[str | None] = mapped_column(String, nullable=True)
    timeframe_weekly_tuesday_begin_time_1: Mapped[str | None] = mapped_column(String, nullable=True)
    timeframe_weekly_tuesday_end_time_1: Mapped[str | None] = mapped_column(String, nullable=True)
    timeframe_weekly_tuesday_begin_time_2: Mapped[str | None] = mapped_column(String, nullable=True)
    timeframe_weekly_tuesday_end_time_2: Mapped[str | None] = mapped_column(String, nullable=True)
    timeframe_weekly_wednesday_begin_time_1: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    timeframe_weekly_wednesday_end_time_1: Mapped[str | None] = mapped_column(String, nullable=True)
    timeframe_weekly_wednesday_begin_time_2: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    timeframe_weekly_wednesday_end_time_2: Mapped[str | None] = mapped_column(String, nullable=True)
    timeframe_weekly_thursday_begin_time_1: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    timeframe_weekly_thursday_end_time_1: Mapped[str | None] = mapped_column(String, nullable=True)
    timeframe_weekly_thursday_begin_time_2: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    timeframe_weekly_thursday_end_time_2: Mapped[str | None] = mapped_column(String, nullable=True)
    timeframe_weekly_friday_begin_time_1: Mapped[str | None] = mapped_column(String, nullable=True)
    timeframe_weekly_friday_end_time_1: Mapped[str | None] = mapped_column(String, nullable=True)
    timeframe_weekly_friday_begin_time_2: Mapped[str | None] = mapped_column(String, nullable=True)
    timeframe_weekly_friday_end_time_2: Mapped[str | None] = mapped_column(String, nullable=True)
    timeframe_weekly_saturday_begin_time_1: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    timeframe_weekly_saturday_end_time_1: Mapped[str | None] = mapped_column(String, nullable=True)
    timeframe_weekly_saturday_begin_time_2: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    timeframe_weekly_saturday_end_time_2: Mapped[str | None] = mapped_column(String, nullable=True)

    # 8 recurrence-* columns + expiry + observance
    timeframe_recurrence_begin_date: Mapped[str | None] = mapped_column(String, nullable=True)
    timeframe_recurrence_type: Mapped[str | None] = mapped_column(String, nullable=True)
    timeframe_recurrence_custom_interval_count: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    timeframe_recurrence_custom_interval: Mapped[str | None] = mapped_column(String, nullable=True)
    timeframe_recurrence_custom_interval_option: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    timeframe_recurrence_end_option: Mapped[str | None] = mapped_column(String, nullable=True)
    timeframe_recurrence_end_date: Mapped[str | None] = mapped_column(String, nullable=True)
    timeframe_expiry_datetime: Mapped[str | None] = mapped_column(String, nullable=True)
    # Real probe data shows this as ``[]``; persist as JSONB so future
    # populated observance dates land losslessly.
    timeframe_next_observance_datetime: Mapped[list[Any]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'[]'::jsonb"),
        default=list,
    )

    raw_response: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
