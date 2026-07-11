"""rate limit columns on platform_credentials

Revision ID: 006_rate_limit_columns
Revises: 005_audit_log
Create Date: 2026-05-12

Per DATA_MODEL.md § 2.4 and NETSAPIENS_API_SPEC.md § 5.4: two nullable INTEGER
columns recording per-credential overrides for the outbound rate limiter. The
limiter itself is Phase 2 (ARCHITECTURE.md § 11); these columns are the data
plane for that work.

NULL means "use the system default from env config." CHECK constraints reject
zero or negative values, which would be nonsensical for a token-bucket refill
rate or burst capacity.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "006_rate_limit_columns"
down_revision: str | None = "005_audit_log"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column(
        "platform_credentials",
        sa.Column("rate_limit_rps", sa.Integer(), nullable=True),
    )
    op.add_column(
        "platform_credentials",
        sa.Column("rate_limit_burst", sa.Integer(), nullable=True),
    )
    # Pass the suffix only; the SQLAlchemy naming convention (app/db/base.py)
    # prepends "ck_platform_credentials_" so the final stored name is
    # ck_platform_credentials_rate_limit_{rps,burst}_positive.
    op.create_check_constraint(
        "rate_limit_rps_positive",
        "platform_credentials",
        "rate_limit_rps IS NULL OR rate_limit_rps > 0",
    )
    op.create_check_constraint(
        "rate_limit_burst_positive",
        "platform_credentials",
        "rate_limit_burst IS NULL OR rate_limit_burst > 0",
    )


def downgrade() -> None:
    op.drop_constraint(
        "rate_limit_burst_positive",
        "platform_credentials",
        type_="check",
    )
    op.drop_constraint(
        "rate_limit_rps_positive",
        "platform_credentials",
        type_="check",
    )
    op.drop_column("platform_credentials", "rate_limit_burst")
    op.drop_column("platform_credentials", "rate_limit_rps")
