"""platform_credentials.portal_username + encrypted portal_password

Revision ID: 025_credential_portal_auth
Revises: 024_tenant_outbound_proxy
Create Date: 2026-06-01

Adds per-credential portal scraper auth (the AA portal writer's
session credentials). The Phase 1 ATLANTECH_PORTAL_PASSWORD env var
was a single-customer-tenant shortcut; multi-tenant deployments need
per-destination-credential portal creds so e.g. 50Tel doesn't get
silently logged into the operator's MyVoip portal.

Five columns added to platform_credentials:
  - portal_username (plaintext, nullable) — the portal login user
  - portal_password_encrypted_dek + portal_password_encrypted +
    portal_password_iv + portal_password_auth_tag — the four-field
    AES-GCM envelope (matching encrypt_credential's EncryptedCredential
    shape; same pattern as tenants.smtp_password_*)

Backward compat: the AA portal writer falls back to
ATLANTECH_PORTAL_PASSWORD when a destination credential has no
portal_username set. Existing operator deployments keep working.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision: str = "025_credential_portal_auth"
down_revision: str | None = "024_tenant_outbound_proxy"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column(
        "platform_credentials",
        sa.Column("portal_username", sa.String(), nullable=True),
    )
    op.add_column(
        "platform_credentials",
        sa.Column("portal_password_encrypted_dek", sa.LargeBinary(), nullable=True),
    )
    op.add_column(
        "platform_credentials",
        sa.Column("portal_password_encrypted", sa.LargeBinary(), nullable=True),
    )
    op.add_column(
        "platform_credentials",
        sa.Column("portal_password_iv", sa.LargeBinary(), nullable=True),
    )
    op.add_column(
        "platform_credentials",
        sa.Column("portal_password_auth_tag", sa.LargeBinary(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("platform_credentials", "portal_password_auth_tag")
    op.drop_column("platform_credentials", "portal_password_iv")
    op.drop_column("platform_credentials", "portal_password_encrypted")
    op.drop_column("platform_credentials", "portal_password_encrypted_dek")
    op.drop_column("platform_credentials", "portal_username")
