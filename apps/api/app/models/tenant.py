"""Tenant model — the workspace for one client."""

from __future__ import annotations

from sqlalchemy import Enum, Index, LargeBinary, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import IdMixin, SoftDeleteMixin, TimestampMixin

TENANT_STATUS_ENUM = Enum(
    "active",
    "suspended",
    "archived",
    name="tenant_status",
    native_enum=True,
    create_type=False,
)


class Tenant(IdMixin, TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "tenants"

    name: Mapped[str] = mapped_column(String, nullable=False)
    slug: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    status: Mapped[str] = mapped_column(
        TENANT_STATUS_ENUM,
        nullable=False,
        server_default=text("'active'"),
    )
    plan: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default=text("'standard'"),
    )
    default_user_password: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="Welcome1",
        server_default=text("'Welcome1'"),
    )

    # Phase 4-MVP per-tenant settings (migration 023).
    # cloud_softphone_cid: display-only — the white-label Acrobits CID
    # (e.g. "MyVoip-1"). SettingsPage surfaces it; future preflight may
    # verify the destination cloudsoftphone template matches.
    cloud_softphone_cid: Mapped[str | None] = mapped_column(String, nullable=True)

    # Per-tenant SIP outbound proxy / core server (migration 024,
    # live-surfaced 2026-05-29). When set, the device writer PUTs this
    # value as device-provisioning-registration-core-server on every
    # migrated device — overrides platform_credentials.provisioning_
    # core_server (the older per-credential default). Lets resellers
    # /operators self-serve their SIP edge.
    outbound_proxy_server: Mapped[str | None] = mapped_column(String, nullable=True)

    # Per-tenant SMTP override. When all 5 are set, the domain writer
    # uses these instead of the operator-wide settings.smtp_* env vars.
    # Partial config -> writer falls back to env. smtp_password is
    # encrypted at rest via the encrypt_credential envelope.
    smtp_from_address: Mapped[str | None] = mapped_column(String, nullable=True)
    smtp_hostname: Mapped[str | None] = mapped_column(String, nullable=True)
    smtp_port: Mapped[str | None] = mapped_column(String, nullable=True)
    smtp_username: Mapped[str | None] = mapped_column(String, nullable=True)
    smtp_password_encrypted_dek: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    smtp_password_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    smtp_password_iv: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    smtp_password_auth_tag: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)

    __table_args__ = (Index("ix_tenants_status", "status"),)
