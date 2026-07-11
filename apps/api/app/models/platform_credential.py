"""PlatformCredential model — encrypted NetSapiens API credentials per tenant."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
)
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import IdMixin, SoftDeleteMixin, TenantMixin, TimestampMixin

CREDENTIAL_ROLE_ENUM = Enum(
    "source",
    "destination",
    name="credential_role",
    native_enum=True,
    create_type=False,
)

# Reused from domain_mapping.py — both columns point at the same Postgres
# type. Declaring it here without create_type avoids a duplicate CREATE TYPE.
POSTSCRIPT_STRATEGY_ENUM = Enum(
    "keep",
    "override",
    name="postscript_strategy",
    native_enum=True,
    create_type=False,
)


class PlatformCredential(IdMixin, TimestampMixin, SoftDeleteMixin, TenantMixin, Base):
    __tablename__ = "platform_credentials"

    # Override TenantMixin: ON DELETE CASCADE per DATA_MODEL.md § 2.4
    tenant_id: Mapped[UUID] = mapped_column(  # type: ignore[assignment]
        PgUUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    label: Mapped[str] = mapped_column(String, nullable=False)
    role: Mapped[str] = mapped_column(CREDENTIAL_ROLE_ENUM, nullable=False)
    base_url: Mapped[str] = mapped_column(String, nullable=False)
    auth_method: Mapped[str] = mapped_column(String, nullable=False)
    encrypted_dek: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    encrypted_payload: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    iv: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    auth_tag: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    last_validated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    last_validation_error: Mapped[str | None] = mapped_column(String, nullable=True)
    rate_limit_rps: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rate_limit_burst: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Outbound proxy / SIP provisioning core-server applied to every
    # migrated device. Only meaningful for destination credentials;
    # the device writer PUTs this as device-provisioning-registration-
    # core-server against /ns-api/v2/phones/{MAC} after each device
    # write. None disables the write.
    provisioning_core_server: Mapped[str | None] = mapped_column(String, nullable=True)

    # Per-credential reseller name (migration 026, 2026-06-22).
    # Atlantech's v2 API on core1-rkv.uc.atlantech.net now requires a
    # ``reseller`` body parameter on /ns-api/v2/domains write operations
    # (the old portal.uc.atlantech.net host didn't). The value is the
    # operator's territory name as shown in the Atlantech portal — e.g.
    # ``My-VoIP``. None = the writer skips passing the parameter (works
    # against platforms where the field isn't required).
    reseller: Mapped[str | None] = mapped_column(String, nullable=True)

    # Per-credential portal scraper auth (migration 025, 2026-06-01).
    # Only meaningful on destination credentials and only used by the
    # AA portal writer (legacy NetSapiens v2 API silently drops the
    # AA menu tier; we replay it via the CakePHP portal form). When
    # portal_username is set, the AA writer authenticates with these
    # values instead of falling back to the operator's
    # ATLANTECH_PORTAL_PASSWORD env var. portal_password is encrypted
    # via the same EncryptedCredential envelope as the main secret.
    portal_username: Mapped[str | None] = mapped_column(String, nullable=True)
    portal_password_encrypted_dek: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    portal_password_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    portal_password_iv: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    portal_password_auth_tag: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)

    # Default mapping rule (Phase 2-vi.2b) — only meaningful on source
    # credentials. When set, the capture-mapping endpoint synthesizes a
    # domain_mappings row from these defaults + the chosen source_domain
    # on first preflight, so an operator running a reseller credential
    # with 600+ child domains doesn't have to hand-configure each row.
    # All four are nullable: NULL means "no default rule" (require an
    # explicit per-domain mapping, original Phase 2 behavior).
    default_destination_credential_id: Mapped[UUID | None] = mapped_column(
        PgUUID(as_uuid=True),
        ForeignKey("platform_credentials.id", ondelete="RESTRICT"),
        nullable=True,
    )
    default_same_domain_name: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    default_postscript_strategy: Mapped[str | None] = mapped_column(
        POSTSCRIPT_STRATEGY_ENUM,
        nullable=True,
    )
    default_destination_postscript: Mapped[str | None] = mapped_column(String, nullable=True)
    # Source-side postscript the capture-mapping endpoint strips when
    # composing destination_domain. NULL = no source postscript (append-
    # only). When set with strategy='override', captured destination =
    # source.removesuffix(default_source_postscript) +
    # default_destination_postscript. Live-surfaced 2026-06-26 after
    # operator was hand-editing every captured mapping to flip
    # same_domain_name=False and type the resolved destination_domain.
    default_source_postscript: Mapped[str | None] = mapped_column(String, nullable=True)

    created_by_user_id: Mapped[UUID] = mapped_column(
        PgUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )

    __table_args__ = (Index("ix_platform_credentials_tenant_role", "tenant_id", "role"),)
