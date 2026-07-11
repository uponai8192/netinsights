"""migration_runs.validation_report

Revision ID: 028_validation_report
Revises: 027_migration_run_task_id
Create Date: 2026-06-26

Adds validation_report JSONB to migration_runs. Populated by the
post-WRITE_ORDER validate step (services.migration.validate) — reads
each entity type's destination list and diffs against
migration_id_mapping rows from this run. Anything we recorded as
written that isn't on destination → "absent" (silent drop, reseller
strip, or eventual-consistency lag — operator decides via
re-validate).
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "028_validation_report"
down_revision: str | None = "027_migration_run_task_id"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column(
        "migration_runs",
        sa.Column("validation_report", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("migration_runs", "validation_report")
