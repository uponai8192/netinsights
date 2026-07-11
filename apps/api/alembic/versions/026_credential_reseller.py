"""platform_credentials.reseller

Revision ID: 026_credential_reseller
Revises: 025_credential_portal_auth
Create Date: 2026-06-22

Adds the per-credential reseller name. Atlantech's v2 API on
core1-rkv.uc.atlantech.net now requires a ``reseller`` body parameter
on /ns-api/v2/domains write operations — without it the API returns
``400 Bad request. Missing parameter 'reseller'.``. The reseller name
is the operator's territory in the Atlantech portal (e.g.,
``My-VoIP``). Used by ``patch_domain_config`` / ``patch_device_config``
when present.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision: str = "026_credential_reseller"
down_revision: str | None = "025_credential_portal_auth"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column(
        "platform_credentials",
        sa.Column("reseller", sa.String(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("platform_credentials", "reseller")
