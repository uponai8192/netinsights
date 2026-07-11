"""PreflightUser model — captured /users record across all service-code variants.

Master inventory for Phase 2-iii. classify_variant is set by
``classify_user(raw)`` in the service layer (NOT a Pydantic
Discriminator; explicit dispatcher handles the empty-string +
whitespace + unknown-value normalization).

is_destination_writable is the Phase 3 hint column — Phase 3's
destination-write engine skips rows where this is false (TOD users,
auto-attendants, unknown service codes).

Polymorphic str|int fields per banked discipline (caller-id-*,
voicemail-greeting-index) are stored as TEXT and stringified at the
service-layer write boundary via the module-level ``_stringify`` helper.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import IdMixin, TenantMixin, TimestampMixin


class PreflightUser(IdMixin, TimestampMixin, TenantMixin, Base):
    __tablename__ = "preflight_user"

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

    # Variant tag + Phase 3 hint
    classify_variant: Mapped[str] = mapped_column(String, nullable=False)
    is_destination_writable: Mapped[bool] = mapped_column(Boolean, nullable=False)

    # Identity
    source_domain: Mapped[str] = mapped_column(String, nullable=False)
    source_user_ext: Mapped[str] = mapped_column(String, nullable=False)
    login_username: Mapped[str] = mapped_column(String, nullable=False)
    service_code: Mapped[str | None] = mapped_column(String, nullable=True)

    # Name + scope
    name_first_name: Mapped[str | None] = mapped_column(String, nullable=True)
    name_last_name: Mapped[str | None] = mapped_column(String, nullable=True)
    user_scope: Mapped[str | None] = mapped_column(String, nullable=True)
    department: Mapped[str | None] = mapped_column(String, nullable=True)
    site: Mapped[str | None] = mapped_column(String, nullable=True)
    language_token: Mapped[str | None] = mapped_column(String, nullable=True)

    # Locale
    time_zone: Mapped[str | None] = mapped_column(String, nullable=True)
    area_code: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Dial
    dial_plan: Mapped[str | None] = mapped_column(String, nullable=True)
    dial_policy: Mapped[str | None] = mapped_column(String, nullable=True)

    # Caller ID (polymorphic str|int — stored as TEXT, _stringify on write)
    caller_id_name: Mapped[str | None] = mapped_column(String, nullable=True)
    caller_id_number: Mapped[str | None] = mapped_column(String, nullable=True)
    caller_id_number_emergency: Mapped[str | None] = mapped_column(String, nullable=True)
    emergency_address_id: Mapped[str | None] = mapped_column(String, nullable=True)
    emergency_address_source: Mapped[str | None] = mapped_column(String, nullable=True)

    # Compliance (load-bearing for Phase 3 write engine)
    recording_configuration: Mapped[str | None] = mapped_column(String, nullable=True)
    call_recordings_hide_from_others_enabled: Mapped[str | None] = mapped_column(
        String, nullable=True
    )

    # Account
    email: Mapped[str | None] = mapped_column(String, nullable=True)
    voicemail_login_pin: Mapped[str | None] = mapped_column(String, nullable=True)
    mfa: Mapped[list[Any]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'[]'::jsonb"),
        default=list,
    )

    # Voicemail config
    vmail_type: Mapped[str | None] = mapped_column(String, nullable=True)
    voicemail_enabled: Mapped[str | None] = mapped_column(String, nullable=True)
    voicemail_transcription_enabled: Mapped[str | None] = mapped_column(String, nullable=True)
    voicemail_greeting_index: Mapped[str | None] = mapped_column(String, nullable=True)
    voicemail_playback_announce_caller_id: Mapped[str | None] = mapped_column(String, nullable=True)
    voicemail_playback_announce_date_time_received: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    voicemail_playback_sort_newest_to_oldest: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    email_send_alert_data_storage_limit_reached_enabled: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    email_send_alert_new_missed_call_enabled: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    email_send_alert_new_voicemail_enabled: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    email_send_alert_new_voicemail_behavior: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    email_send_alert_new_voicemail_cc_list_csv: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    limits_max_data_storage_kilobytes: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Audit
    raw_response: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    __table_args__ = (
        CheckConstraint(
            "classify_variant IN ('standard', 'auto_attendant', "
            "'queue_or_park', 'time_of_day', 'unknown')",
            name="preflight_user_classify_variant_check",
        ),
        UniqueConstraint(
            "preflight_run_id",
            "source_user_ext",
            name="uq_preflight_user_run_ext",
        ),
    )
