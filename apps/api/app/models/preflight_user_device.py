"""PreflightUserDevice model — captured /domains/{d}/users/{ext}/devices record.

Phase 2-iv per-user endpoint capture. classify_endpoint_type carries
the Phase 3 dispatch decision via classify_device_endpoint() in the
service layer (NOT a Pydantic Discriminator; explicit dispatcher per
Section 1 D3 / Discipline 18 of Phase 2-iii precedent on classifier
patterns). is_destination_writable is the Phase 3 hint column.

Two encrypted secret fields (device_provisioning_password and
device_sip_registration_password) share one encrypted_dek per row
(Discipline 13). Discipline 18 invariant enforced at the service
layer in encrypt_row_fields.

FK CASCADE to preflight_user (parent-child precedent from 2-ii.5 /
2-iii). Uniqueness on (run, user, device).

source_domain and source_user_ext are denormalized from preflight_user
for query convenience (Phase 2-iii precedent).

Discipline 19 split: the live model imports ENDPOINT_TYPES_CHECK_EXPR
from app.models._endpoint_types (live constants). The migration file
freezes its own copy inline. This is the intended split.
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
    LargeBinary,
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
from app.models._endpoint_types import ENDPOINT_TYPES_CHECK_EXPR


class PreflightUserDevice(IdMixin, TimestampMixin, TenantMixin, Base):
    __tablename__ = "preflight_user_device"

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
    preflight_user_id: Mapped[UUID] = mapped_column(
        PgUUID(as_uuid=True),
        ForeignKey("preflight_user.id", ondelete="CASCADE"),
        nullable=False,
    )

    # Identity
    source_domain: Mapped[str] = mapped_column(String, nullable=False)
    source_user_ext: Mapped[str] = mapped_column(String, nullable=False)
    device: Mapped[str] = mapped_column(String, nullable=False)
    login_username: Mapped[str | None] = mapped_column(String, nullable=True)
    name_full_name: Mapped[str | None] = mapped_column(String, nullable=True)

    # Classification + Phase 3 hint
    classify_endpoint_type: Mapped[str] = mapped_column(String, nullable=False)
    is_destination_writable: Mapped[bool] = mapped_column(Boolean, nullable=False)

    # Primary device fields (TEXT NULL)
    device_provisioning_mac_address: Mapped[str | None] = mapped_column(String, nullable=True)
    device_sip_registration_user_agent: Mapped[str | None] = mapped_column(String, nullable=True)
    device_sip_registration_state: Mapped[str | None] = mapped_column(String, nullable=True)
    device_sip_registration_uri: Mapped[str | None] = mapped_column(String, nullable=True)
    emergency_address_id: Mapped[str | None] = mapped_column(String, nullable=True)
    caller_id_number_emergency: Mapped[str | None] = mapped_column(String, nullable=True)

    # Integer
    device_provisioning_line: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Secondary device fields (TEXT NULL)
    device_provisioning_username: Mapped[str | None] = mapped_column(String, nullable=True)
    device_provisioning_registration_core_server: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    device_provisioning_sip_transport_protocol: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    device_provisioning_overrides: Mapped[str | None] = mapped_column(String, nullable=True)
    device_models_model: Mapped[str | None] = mapped_column(String, nullable=True)
    device_level_call_recording_enabled: Mapped[str | None] = mapped_column(String, nullable=True)
    device_srtp_enabled: Mapped[str | None] = mapped_column(String, nullable=True)
    device_push_enabled: Mapped[str | None] = mapped_column(String, nullable=True)
    device_force_notify_new_voicemails_enabled: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    auto_answer_enabled: Mapped[str | None] = mapped_column(String, nullable=True)
    core_server: Mapped[str | None] = mapped_column(String, nullable=True)
    emergency_address_source_ip_address: Mapped[str | None] = mapped_column(String, nullable=True)

    # Encryption envelope — 2 secret fields share one row-DEK (Discipline 13).
    # Discipline 18 invariant enforced at service.
    encrypted_dek: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    device_provisioning_password_encrypted: Mapped[bytes | None] = mapped_column(
        LargeBinary, nullable=True
    )
    device_provisioning_password_iv: Mapped[bytes | None] = mapped_column(
        LargeBinary, nullable=True
    )
    device_provisioning_password_auth_tag: Mapped[bytes | None] = mapped_column(
        LargeBinary, nullable=True
    )
    device_provisioning_password_present: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("false"),
    )
    device_sip_registration_password_encrypted: Mapped[bytes | None] = mapped_column(
        LargeBinary, nullable=True
    )
    device_sip_registration_password_iv: Mapped[bytes | None] = mapped_column(
        LargeBinary, nullable=True
    )
    device_sip_registration_password_auth_tag: Mapped[bytes | None] = mapped_column(
        LargeBinary, nullable=True
    )
    device_sip_registration_password_present: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("false"),
    )

    # Audit
    raw_response: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    __table_args__ = (
        CheckConstraint(
            ENDPOINT_TYPES_CHECK_EXPR,
            name="preflight_user_device_classify_endpoint_type_check",
        ),
        UniqueConstraint(
            "preflight_run_id",
            "preflight_user_id",
            "device",
            name="uq_preflight_user_device_run_user_device",
        ),
    )
