"""MigrationRun model — one row per source→destination migration invocation.

Phase 3-MVP write foundation. Distinct from PreflightRun (read-only
capture); a migration run carries write + idempotency state.

``preflight_run_id`` is NOT NULL per Section 1 D12 LOCKED — the
writer reads ALL source entity data from that preflight run's
captured ``preflight_*`` tables. A migration cannot exist without a
preflight run. Operator workflow: preflight → review → migrate.

No soft-delete: migration runs are historical records, kept until
the parent tenant is deleted via CASCADE.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import IdMixin, TenantMixin, TimestampMixin


class MigrationRun(IdMixin, TimestampMixin, TenantMixin, Base):
    __tablename__ = "migration_runs"

    # TenantMixin override: CASCADE matches the preflight_runs
    # precedent and overrides the mixin's default RESTRICT.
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
    # D12 LOCKED: the writer reads all source entity data from this
    # preflight run's captured preflight_* tables.
    preflight_run_id: Mapped[UUID] = mapped_column(
        PgUUID(as_uuid=True),
        ForeignKey("preflight_runs.id", ondelete="RESTRICT"),
        nullable=False,
    )
    # Status string (pending | running | completed | failed). Plain
    # VARCHAR for MVP — the four values are checked in app code; no
    # new enum type.
    status: Mapped[str] = mapped_column(String, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    error_message: Mapped[str | None] = mapped_column(String, nullable=True)
    # Worker-side set-point — populated by the task body at the
    # pending → running transition (mirrors preflight_runs). Used by
    # POST /api/migration-runs/{id}/kill so the operator can revoke a
    # stuck task instead of restarting the whole worker.
    celery_task_id: Mapped[str | None] = mapped_column(String, nullable=True)
    # Non-fatal anomalies surfaced during the write pass.
    warnings: Mapped[list[Any]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'[]'::jsonb"),
        default=list,
    )
    # The D8 validation-count report, written at run end.
    report: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    # Post-WRITE_ORDER existence-check report — diffs migration_id_mapping
    # rows against destination list endpoints. Catches Atlantech silent
    # drops / reseller strips / eventual-consistency lag that the writers'
    # at-write verification can't catch. Re-runnable via POST
    # /api/migration-runs/{id}/validate; overwritten each run.
    validation_report: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
