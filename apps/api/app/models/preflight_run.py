"""PreflightRun model — one row per source-platform capture invocation."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import DateTime, Enum, ForeignKey, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import IdMixin, TenantMixin, TimestampMixin

PREFLIGHT_RUN_STATUS_ENUM = Enum(
    "pending",
    "running",
    "completed",
    "failed",
    name="preflight_run_status",
    native_enum=True,
    create_type=False,
)


class PreflightRun(IdMixin, TimestampMixin, TenantMixin, Base):
    """A single preflight invocation against a (mapping, source-credential) pair.

    No soft-delete: preflight runs are historical records; we keep them
    forever (or until the parent tenant is deleted via CASCADE).
    """

    __tablename__ = "preflight_runs"

    tenant_id: Mapped[UUID] = mapped_column(  # type: ignore[assignment]
        PgUUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    mapping_id: Mapped[UUID] = mapped_column(
        PgUUID(as_uuid=True),
        ForeignKey("domain_mappings.id", ondelete="RESTRICT"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(PREFLIGHT_RUN_STATUS_ENUM, nullable=False)
    # Phase 2-v: Celery task id for log correlation. Set by the task
    # entry point at the pending → running transition; NULL forever
    # for rows that fail at broker-enqueue time per Section 1 AQ1.
    # Debug-only — NOT exposed in any API response per §2.6 + §4.3.
    celery_task_id: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    error_message: Mapped[str | None] = mapped_column(String, nullable=True)
    # Non-fatal capture anomalies. ``error_message`` is for fatal failures
    # (the run could not complete); ``warnings`` is for things the run
    # successfully captured but that look misaligned and warrant operator
    # attention (e.g., a dial rule references a DID the domain doesn't own).
    warnings: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'[]'::jsonb"),
        default=list,
    )
