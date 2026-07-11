"""MigrationIdMapping model — source→destination entity-id correspondence.

Phase 3-MVP. One row per (migration_run, source entity). Records
the destination platform's id for each source entity written (or
discovered already-present), supporting the Section 1 D4 read-first
idempotency lookup.

Rows are immutable once written — ``created_at`` only, no
``updated_at``, no trigger (Section 1 §1.3). A re-run of the same
migration writes fresh rows under a new migration_run_id; existing
rows are never mutated.

The UNIQUE (migration_run_id, source_entity_type, source_entity_id)
constraint is the idempotency anchor: a given source entity maps to
exactly one destination id per run.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import IdMixin, TenantMixin


class MigrationIdMapping(IdMixin, TenantMixin, Base):
    __tablename__ = "migration_id_mapping"

    # TenantMixin override: CASCADE overrides the mixin's default
    # RESTRICT (consistent with migration_runs).
    tenant_id: Mapped[UUID] = mapped_column(  # type: ignore[assignment]
        PgUUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    migration_run_id: Mapped[UUID] = mapped_column(
        PgUUID(as_uuid=True),
        ForeignKey("migration_runs.id", ondelete="CASCADE"),
        nullable=False,
    )
    # Source entity type — one of: domain, user, address, device,
    # phone_number, time_frame, dial_plan, dial_rule, answer_rule,
    # call_queue, queue_agent, auto_attendant, aa_menu_node,
    # audio_prompt (Section 1 D3).
    source_entity_type: Mapped[str] = mapped_column(String, nullable=False)
    # Source identity — extension / name / composite, whatever the
    # source platform uses for that entity type.
    source_entity_id: Mapped[str] = mapped_column(String, nullable=False)
    # The destination platform's assigned id for the written entity.
    destination_entity_id: Mapped[str] = mapped_column(String, nullable=False)
    # 'created' | 'skipped_exists' — the D4 read-first outcome.
    idempotency_action: Mapped[str] = mapped_column(String, nullable=False)

    # Immutable rows — created_at only, no updated_at (no TimestampMixin).
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    __table_args__ = (
        UniqueConstraint(
            "migration_run_id",
            "source_entity_type",
            "source_entity_id",
            name="uq_migration_id_mapping_run_entity",
        ),
    )
