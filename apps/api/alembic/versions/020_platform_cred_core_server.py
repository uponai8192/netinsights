"""platform_credentials.provisioning_core_server

Revision ID: 020_platform_cred_core_server
Revises: 019_queue_list_to_str
Create Date: 2026-05-23

Adds the per-credential outbound-proxy / provisioning core-server value
applied to migrated devices. Only meaningful for destination
credentials; the device writer PUTs this value as
``device-provisioning-registration-core-server`` against
``/ns-api/v2/phones/{MAC}`` after each device write (the only API path
that accepts the field for write).
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision: str = "020_platform_cred_core_server"
down_revision: str | None = "019_queue_list_to_str"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column(
        "platform_credentials",
        sa.Column("provisioning_core_server", sa.String(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("platform_credentials", "provisioning_core_server")
