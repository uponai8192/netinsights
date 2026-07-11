"""PreflightDomain model — captured source-domain configuration.

Structured columns for the ~30 fields we care about plus a ``raw_response``
JSONB with the unmodified API response. The structured columns are what
queries / planners read; ``raw_response`` is the audit trail and recovery
path if we add a new structured column later.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Integer, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import IdMixin, TenantMixin, TimestampMixin


class PreflightDomain(IdMixin, TimestampMixin, TenantMixin, Base):
    __tablename__ = "preflight_domain"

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

    # Identity
    source_domain: Mapped[str] = mapped_column(String, nullable=False)
    reseller: Mapped[str | None] = mapped_column(String, nullable=True)
    description: Mapped[str | None] = mapped_column(String, nullable=True)

    # Basic + defaults
    email_send_from_address: Mapped[str | None] = mapped_column(String, nullable=True)
    domain_type: Mapped[str | None] = mapped_column(String, nullable=True)
    is_domain_locked: Mapped[str | None] = mapped_column(String, nullable=True)
    single_sign_on_enabled: Mapped[str | None] = mapped_column(String, nullable=True)
    dial_policy: Mapped[str | None] = mapped_column(String, nullable=True)
    language_token: Mapped[str | None] = mapped_column(String, nullable=True)
    time_zone: Mapped[str | None] = mapped_column(String, nullable=True)

    # Caller ID
    area_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    caller_id_name: Mapped[str | None] = mapped_column(String, nullable=True)
    caller_id_number: Mapped[str | None] = mapped_column(String, nullable=True)
    caller_id_number_emergency: Mapped[str | None] = mapped_column(String, nullable=True)

    # MoH / voicemail toggles
    music_on_hold_enabled: Mapped[str | None] = mapped_column(String, nullable=True)
    music_on_hold_randomized_enabled: Mapped[str | None] = mapped_column(String, nullable=True)
    voicemail_transcription_enabled: Mapped[str | None] = mapped_column(String, nullable=True)
    voicemail_user_control_enabled: Mapped[str | None] = mapped_column(String, nullable=True)

    # Limits
    limits_max_users: Mapped[int | None] = mapped_column(Integer, nullable=True)
    limits_max_departments: Mapped[int | None] = mapped_column(Integer, nullable=True)
    limits_max_sites: Mapped[int | None] = mapped_column(Integer, nullable=True)
    limits_max_auto_attendants: Mapped[int | None] = mapped_column(Integer, nullable=True)
    limits_max_call_queues: Mapped[int | None] = mapped_column(Integer, nullable=True)
    limits_max_conferences: Mapped[int | None] = mapped_column(Integer, nullable=True)
    limits_max_active_calls_total: Mapped[int | None] = mapped_column(Integer, nullable=True)
    limits_max_active_calls_offnet: Mapped[int | None] = mapped_column(Integer, nullable=True)
    limits_max_fax_accounts: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_call_minute: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Recording + STIR
    recording_configuration: Mapped[str | None] = mapped_column(String, nullable=True)
    is_stir_enabled: Mapped[str | None] = mapped_column(String, nullable=True)
    is_ivr_forward_change_blocked: Mapped[str | None] = mapped_column(String, nullable=True)
    music_on_ring_enabled: Mapped[str | None] = mapped_column(String, nullable=True)

    # Reference (FK target is captured in preflight_address)
    source_emergency_address_id: Mapped[str | None] = mapped_column(String, nullable=True)

    # Audit trail
    raw_response: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
