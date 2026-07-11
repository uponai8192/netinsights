"""PreflightAutoAttendant — captured /domains/{d}/autoattendants discovery record.

5-field discovery shape only. The recursive menu-tree at ``read_path``
is DEFERRED to 2-iii.5; ``read_path`` is captured verbatim so the
follow-up can fetch the tree without re-running discovery.

``source_user_ext`` is a soft ref to ``preflight_user.source_user_ext``
(the AA's underlying user record with ``service-code="system-aa"``).
Per Section 5 Q4 banked discipline, no FK enforces it — alignment
warnings surface drift instead.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, String, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import IdMixin, TenantMixin, TimestampMixin


class PreflightAutoAttendant(IdMixin, TimestampMixin, TenantMixin, Base):
    __tablename__ = "preflight_auto_attendant"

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

    attendant_name: Mapped[str] = mapped_column(String, nullable=False)
    source_user_ext: Mapped[str] = mapped_column(String, nullable=False)
    starting_prompt: Mapped[str | None] = mapped_column(String, nullable=True)
    read_path: Mapped[str | None] = mapped_column(String, nullable=True)
    timeframes: Mapped[list[Any]] = mapped_column(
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

    __table_args__ = (
        UniqueConstraint(
            "preflight_run_id",
            "source_user_ext",
            name="uq_preflight_auto_attendant_run_user",
        ),
    )
