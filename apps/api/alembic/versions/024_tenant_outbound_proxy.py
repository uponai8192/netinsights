"""tenants.outbound_proxy_server

Revision ID: 024_tenant_outbound_proxy
Revises: 023_tenant_smtp_cloud_id
Create Date: 2026-05-29

Per-tenant SIP outbound proxy (e.g. "MyVoip-1", "core1-rkv"). The
migration tool's device writer PUTs this value as
``device-provisioning-registration-core-server`` against
``/ns-api/v2/phones/{MAC}`` on every migrated device.

Precedence: tenants.outbound_proxy_server (when set) overrides
platform_credentials.provisioning_core_server (the older per-
credential default). Tenant-level lets each reseller / operator
configure their own SIP edge without having to update every
destination credential row, which is what the Phase 1 column
required.

Live-surfaced 2026-05-29: the operator switched from Atlantech's
core1-rkv to a self-hosted MyVoip-1 and needed a self-service
field on the SettingsPage rather than going through a developer
to update credential rows by hand.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision: str = "024_tenant_outbound_proxy"
down_revision: str | None = "023_tenant_smtp_cloud_id"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column(
        "tenants",
        sa.Column("outbound_proxy_server", sa.String(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("tenants", "outbound_proxy_server")
