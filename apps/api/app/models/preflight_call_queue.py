"""PreflightCallQueue — unified queue + park record.

``callqueue_dispatch_type`` is structural metadata (NOT a Pydantic
Discriminator per Section 4 D3). Indexed because Phase 3 will filter
``WHERE callqueue_dispatch_type = '-'`` to enumerate parks vs queues
on the write side.

Field-shape divergence between list and detail endpoints handled by
declaring divergent fields Optional. ``raw_response`` carries both
endpoints' raw bags as ``{"list_endpoint": ..., "detail_endpoint": ...}``
per the multi-endpoint merge discipline (HANDOFF.md "Multi-endpoint
merge into one row").

``recording_configuration`` is the load-bearing 🔴 compliance field
sourced from the detail endpoint via N+1 fetch.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Integer, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import IdMixin, TenantMixin, TimestampMixin


class PreflightCallQueue(IdMixin, TimestampMixin, TenantMixin, Base):
    __tablename__ = "preflight_call_queue"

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

    # Identity + structural-metadata discriminator
    source_domain: Mapped[str] = mapped_column(String, nullable=False)
    source_callqueue_ext: Mapped[str] = mapped_column(String, nullable=False)
    description: Mapped[str | None] = mapped_column(String, nullable=True)
    callqueue_dispatch_type: Mapped[str | None] = mapped_column(String, nullable=True)

    # Common (queue + park)
    callqueue_calculate_statistics: Mapped[str | None] = mapped_column(String, nullable=True)
    callqueue_agent_auto_logout_after_missed: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    callqueue_agent_dispatch_timeout_seconds: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )
    callqueue_debug: Mapped[str | None] = mapped_column(String, nullable=True)
    callqueue_force_full_intro_playback: Mapped[str | None] = mapped_column(String, nullable=True)
    callqueue_max_callback_queueing_hours: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )
    callqueue_max_current_callers_to_accept_new_callers: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )
    callqueue_max_current_wait_to_accept_new_callers_seconds: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )
    callqueue_max_wait_timeout_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    callqueue_require_available_agents_to_accept_new_callers: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    callqueue_sms_enable: Mapped[str | None] = mapped_column(String, nullable=True)
    site: Mapped[str | None] = mapped_column(String, nullable=True)
    subscriber_group: Mapped[str | None] = mapped_column(String, nullable=True)

    # Compliance (detail endpoint only — load-bearing)
    recording_configuration: Mapped[str | None] = mapped_column(String, nullable=True)

    # Queue-only (NULL on parks)
    callqueue_count_agents_total: Mapped[int | None] = mapped_column(Integer, nullable=True)
    callqueue_sim_ring_1st_round: Mapped[int | None] = mapped_column(Integer, nullable=True)
    callqueue_sim_ring_increment: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # List-only runtime aggregates (Phase 3 ignores)
    agent_loggedin_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    callqueue_count_agents_available: Mapped[int | None] = mapped_column(Integer, nullable=True)
    active_queued_calls_total_current: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Unknown-shape field — probe shows null; populated shape TBD
    callqueue_source_match: Mapped[Any | None] = mapped_column(JSONB, nullable=True)

    raw_response: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    __table_args__ = (
        UniqueConstraint(
            "preflight_run_id",
            "source_callqueue_ext",
            name="uq_preflight_call_queue_run_ext",
        ),
    )
