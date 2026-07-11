"""PreflightPhone model — captured /domains/{d}/phones master record.

Phase 2-iv master inventory of physical phone provisioning records.
24 SIP URI slots enumerated explicitly per Section 4 C1 — no loops,
no array columns. Mirrors migration 014_preflight_device_capture
column-for-column.

Decorated keys like
`device-provisioning-sip-uri-1-shared-line-enabled;private==no;shared==yes`
are captured in raw_response only (Discipline 17 / S1 path a).

One encrypted secret field (device_provisioning_password) under the
per-row shared-DEK envelope (Discipline 13). Discipline 18 invariant
(encrypted_dek non-NULL iff any *_present=true) is enforced at the
service layer in encrypt_row_fields.

source_domain is denormalized from preflight_domain for query
convenience (Phase 2-iii precedent). MAC is nullable per Section 1
final lock to accommodate future shape variation (Algo door phones,
edge-case provisioning records); per-domain-per-run uniqueness is
enforced by the partial unique index when MAC is populated.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    LargeBinary,
    String,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import IdMixin, TenantMixin, TimestampMixin


class PreflightPhone(IdMixin, TimestampMixin, TenantMixin, Base):
    __tablename__ = "preflight_phone"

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

    # Identity
    source_domain: Mapped[str] = mapped_column(String, nullable=False)
    device_provisioning_mac_address: Mapped[str | None] = mapped_column(String, nullable=True)

    # Provisioning
    device_provisioning_username: Mapped[str | None] = mapped_column(String, nullable=True)
    device_provisioning_registration_core_server: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    device_provisioning_sip_transport_protocol: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    device_models_brand_and_model: Mapped[str | None] = mapped_column(String, nullable=True)

    # SIP URI slots — 24 enumerated explicitly (C1 lock).
    device_provisioning_sip_uri_1: Mapped[str | None] = mapped_column(String, nullable=True)
    device_provisioning_sip_uri_2: Mapped[str | None] = mapped_column(String, nullable=True)
    device_provisioning_sip_uri_3: Mapped[str | None] = mapped_column(String, nullable=True)
    device_provisioning_sip_uri_4: Mapped[str | None] = mapped_column(String, nullable=True)
    device_provisioning_sip_uri_5: Mapped[str | None] = mapped_column(String, nullable=True)
    device_provisioning_sip_uri_6: Mapped[str | None] = mapped_column(String, nullable=True)
    device_provisioning_sip_uri_7: Mapped[str | None] = mapped_column(String, nullable=True)
    device_provisioning_sip_uri_8: Mapped[str | None] = mapped_column(String, nullable=True)
    device_provisioning_sip_uri_9: Mapped[str | None] = mapped_column(String, nullable=True)
    device_provisioning_sip_uri_10: Mapped[str | None] = mapped_column(String, nullable=True)
    device_provisioning_sip_uri_11: Mapped[str | None] = mapped_column(String, nullable=True)
    device_provisioning_sip_uri_12: Mapped[str | None] = mapped_column(String, nullable=True)
    device_provisioning_sip_uri_13: Mapped[str | None] = mapped_column(String, nullable=True)
    device_provisioning_sip_uri_14: Mapped[str | None] = mapped_column(String, nullable=True)
    device_provisioning_sip_uri_15: Mapped[str | None] = mapped_column(String, nullable=True)
    device_provisioning_sip_uri_16: Mapped[str | None] = mapped_column(String, nullable=True)
    device_provisioning_sip_uri_17: Mapped[str | None] = mapped_column(String, nullable=True)
    device_provisioning_sip_uri_18: Mapped[str | None] = mapped_column(String, nullable=True)
    device_provisioning_sip_uri_19: Mapped[str | None] = mapped_column(String, nullable=True)
    device_provisioning_sip_uri_20: Mapped[str | None] = mapped_column(String, nullable=True)
    device_provisioning_sip_uri_21: Mapped[str | None] = mapped_column(String, nullable=True)
    device_provisioning_sip_uri_22: Mapped[str | None] = mapped_column(String, nullable=True)
    device_provisioning_sip_uri_23: Mapped[str | None] = mapped_column(String, nullable=True)
    device_provisioning_sip_uri_24: Mapped[str | None] = mapped_column(String, nullable=True)

    # Secondary fields (TEXT NULL)
    device_models_overrides_blob: Mapped[str | None] = mapped_column(String, nullable=True)
    device_sip_registration_state: Mapped[str | None] = mapped_column(String, nullable=True)
    device_sip_registration_expires_datetime: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    device_provisioning_last_retrieved_datetime: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    dir_inc: Mapped[str | None] = mapped_column(String, nullable=True)
    notes: Mapped[str | None] = mapped_column(String, nullable=True)
    global_one_time_pass: Mapped[str | None] = mapped_column(String, nullable=True)
    reseller: Mapped[str | None] = mapped_column(String, nullable=True)

    # Encryption envelope (1 secret field; encrypted_dek shared with
    # preflight_user_device's 2-field envelope for service-layer uniformity).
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

    # Audit
    raw_response: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    __table_args__ = (
        Index(
            "uq_preflight_phone_run_domain_mac",
            "preflight_run_id",
            "preflight_domain_id",
            "device_provisioning_mac_address",
            unique=True,
            postgresql_where=text("device_provisioning_mac_address IS NOT NULL"),
        ),
    )
