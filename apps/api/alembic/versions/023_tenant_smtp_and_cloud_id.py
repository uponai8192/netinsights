"""tenants.cloud_softphone_cid + per-tenant SMTP

Revision ID: 023_tenant_smtp_cloud_id
Revises: 022_agent_login_optional
Create Date: 2026-05-29

Phase 4-MVP per-tenant settings expansion. Adds two operator-tunable
config surfaces to the tenants table:

1. ``cloud_softphone_cid`` — plaintext display field. The white-label
   Acrobits Cloud Softphone CID for this tenant's deployment (e.g.
   "MyVoip-1"). Display-only at this revision: the SettingsPage shows
   it, the Mappings page may surface "install <build> with these
   settings", and a future preflight check can verify the destination
   cloudsoftphone template's CID matches before allowing a run.

2. Per-tenant SMTP override (5 fields). When all five are set, the
   domain writer's ``_patch_smtp_config`` uses these values instead of
   the operator-wide ``settings.smtp_*`` env vars. Partial config →
   falls back to env vars. Backward compatible — tenants that don't
   set their own SMTP keep using the operator's defaults.

   ``smtp_password`` is encrypted at rest with the same DEK + KMS
   envelope pattern as ``platform_credentials.encrypted_payload`` —
   the value is genuinely sensitive (Mailgun API key, etc.). The four
   ``smtp_password_*`` columns map 1:1 to
   ``app.services.encryption.EncryptedCredential``.

All columns nullable. Existing rows get NULL for everything; the
fallback path keeps them on operator-wide config.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision: str = "023_tenant_smtp_cloud_id"
down_revision: str | None = "022_agent_login_optional"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column(
        "tenants",
        sa.Column("cloud_softphone_cid", sa.String(), nullable=True),
    )
    op.add_column("tenants", sa.Column("smtp_from_address", sa.String(), nullable=True))
    op.add_column("tenants", sa.Column("smtp_hostname", sa.String(), nullable=True))
    op.add_column("tenants", sa.Column("smtp_port", sa.String(), nullable=True))
    op.add_column("tenants", sa.Column("smtp_username", sa.String(), nullable=True))
    # smtp_password — four-field encryption envelope (encrypt_credential).
    op.add_column(
        "tenants",
        sa.Column("smtp_password_encrypted_dek", sa.LargeBinary(), nullable=True),
    )
    op.add_column(
        "tenants",
        sa.Column("smtp_password_encrypted", sa.LargeBinary(), nullable=True),
    )
    op.add_column("tenants", sa.Column("smtp_password_iv", sa.LargeBinary(), nullable=True))
    op.add_column(
        "tenants",
        sa.Column("smtp_password_auth_tag", sa.LargeBinary(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("tenants", "smtp_password_auth_tag")
    op.drop_column("tenants", "smtp_password_iv")
    op.drop_column("tenants", "smtp_password_encrypted")
    op.drop_column("tenants", "smtp_password_encrypted_dek")
    op.drop_column("tenants", "smtp_username")
    op.drop_column("tenants", "smtp_port")
    op.drop_column("tenants", "smtp_hostname")
    op.drop_column("tenants", "smtp_from_address")
    op.drop_column("tenants", "cloud_softphone_cid")
