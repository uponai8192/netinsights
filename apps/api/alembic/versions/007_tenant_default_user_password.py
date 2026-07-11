"""tenant default end-user password

Revision ID: 007_tenant_default_user_password
Revises: 006_rate_limit_columns
Create Date: 2026-05-13

Per DATA_MODEL.md § 2.1 and PRODUCT_SPEC.md § 2.3.1: adds the
default_user_password column to tenants. Plaintext by design — the value
is shared knowledge (tenant configures it, intends to communicate it to
end users during migration). Server default 'Welcome1' backfills existing
rows and remains in place so test fixtures and edge-case inserts don't
fail when the column is omitted; matches the convention established by
the status and plan columns in migration 001.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "007_tenant_default_user_password"
down_revision: str | None = "006_rate_limit_columns"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column(
        "tenants",
        sa.Column(
            "default_user_password",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'Welcome1'"),
        ),
    )


def downgrade() -> None:
    op.drop_column("tenants", "default_user_password")
