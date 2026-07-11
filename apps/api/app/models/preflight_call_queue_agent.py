"""PreflightCallQueueAgent — captured queue-agent record.

One row per agent record. The primary identity is ``callqueue_agent_id``
(SIP URI like ``sip:221a@abcrefrigeration.com``) — unique across the
domain, multiple per user because each user can have several
device-suffix variants (a/c/i).

Captured via the BULK ``/domains/{d}/agents`` endpoint per Section 4 D3.
Per-queue endpoint exists but returns a subset; bulk strictly dominates
(one HTTP call per domain regardless of queue count).

``source_callqueue_ext`` and ``login_username`` are soft refs (no FK)
to ``preflight_call_queue`` and ``preflight_user``. Alignment warnings
fire on drift per Section 3.5.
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


class PreflightCallQueueAgent(IdMixin, TimestampMixin, TenantMixin, Base):
    __tablename__ = "preflight_call_queue_agent"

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

    # Identity + soft refs
    source_domain: Mapped[str] = mapped_column(String, nullable=False)
    source_callqueue_ext: Mapped[str] = mapped_column(String, nullable=False)
    callqueue_agent_id: Mapped[str] = mapped_column(String, nullable=False)
    # Nullable per migration 022 — offnet entries in the /agents
    # endpoint response have no login-username (they're external
    # phone numbers in a queue's call list, not SIP users).
    # Table name is singular preflight_call_queue_agent (not plural).
    login_username: Mapped[str | None] = mapped_column(String, nullable=True)

    # Identity fields
    name_first_name: Mapped[str | None] = mapped_column(String, nullable=True)
    name_last_name: Mapped[str | None] = mapped_column(String, nullable=True)
    name_full_name: Mapped[str | None] = mapped_column(String, nullable=True)
    ordinal_order: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Agent config
    callqueue_agent_availability_type: Mapped[str | None] = mapped_column(String, nullable=True)
    callqueue_agent_availability_for_dispatch: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    callqueue_agent_wrap_up_allowance_seconds: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )
    callqueue_agent_has_registered_devices: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    callqueue_agent_dispatch_queue_priority_ordinal: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )
    auto_ans: Mapped[str | None] = mapped_column(String, nullable=True)

    # Bulk-endpoint-only summary (Optional; NULL if per-queue endpoint used).
    # VARCHAR, not INT — the bulk endpoint returns a comma-separated string
    # ("2000,2001") for agents in multiple queues (migration 019).
    queue_list: Mapped[str | None] = mapped_column(String, nullable=True)
    queue_list_status: Mapped[str | None] = mapped_column(String, nullable=True)

    raw_response: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    __table_args__ = (
        UniqueConstraint(
            "preflight_run_id",
            "callqueue_agent_id",
            name="uq_preflight_call_queue_agent_run_sip",
        ),
    )
