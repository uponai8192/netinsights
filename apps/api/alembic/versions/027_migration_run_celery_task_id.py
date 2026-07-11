"""migration_runs.celery_task_id

Revision ID: 027_migration_run_task_id
Revises: 026_credential_reseller
Create Date: 2026-06-25

Adds celery_task_id to migration_runs (preflight_runs already had it).
Persisted from the task body's self.request.id at the pending → running
transition; consumed by POST /api/migration-runs/{id}/kill so the
operator can surgically revoke a stuck task instead of restarting the
whole worker (which kills every in-flight migration).
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision: str = "027_migration_run_task_id"
down_revision: str | None = "026_credential_reseller"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column(
        "migration_runs",
        sa.Column("celery_task_id", sa.String(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("migration_runs", "celery_task_id")
