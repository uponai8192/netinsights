"""PreflightUserAnswerRule — captured per-user routing rule.

Child of preflight_user (FK CASCADE — parent-child within entity
hierarchy precedent from 2-ii.5 ``preflight_time_frame_days_of_week``).

Six structured top-level columns are queryable; the 7 heterogeneous
nested sub-objects (call-screening, do-not-disturb, forward-*,
simultaneous-ring) live only in raw_response JSONB. The
``parameters`` arrays inside those sub-objects are mixed str|int
(e.g. ``["<OwnDevices>", 221]``) — captured verbatim.

``source_user_ext`` is denormalized from the parent for query
convenience (Section 4 review accepted: 30 bytes/row trade-off).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import IdMixin, TenantMixin, TimestampMixin


class PreflightUserAnswerRule(IdMixin, TimestampMixin, TenantMixin, Base):
    __tablename__ = "preflight_user_answer_rule"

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
    preflight_user_id: Mapped[UUID] = mapped_column(
        PgUUID(as_uuid=True),
        ForeignKey("preflight_user.id", ondelete="CASCADE"),
        nullable=False,
    )

    source_domain: Mapped[str] = mapped_column(String, nullable=False)
    source_user_ext: Mapped[str] = mapped_column(String, nullable=False)
    source_time_frame_name: Mapped[str] = mapped_column(String, nullable=False)
    ordinal_priority: Mapped[int] = mapped_column(Integer, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False)
    enabled: Mapped[str | None] = mapped_column(String, nullable=True)

    raw_response: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    __table_args__ = (
        UniqueConstraint(
            "preflight_run_id",
            "preflight_user_id",
            "ordinal_priority",
            name="uq_preflight_user_answer_rule_run_user_ordinal",
        ),
    )
