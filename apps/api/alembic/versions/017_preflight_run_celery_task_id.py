"""preflight_runs celery_task_id correlation column (Phase 2-v)

Revision ID: 017_preflight_run_celery_task_id
Revises: 016_preflight_aa_menu_node
Create Date: 2026-05-19

Phase 2-v: adds a VARCHAR(255) NULL ``celery_task_id`` column to
``preflight_runs`` for operator-side correlation between the DB run
row and Celery worker logs (`celery inspect active`).

Per Section 2 §2.2 LOCKED ADD decision:
  - Column type: VARCHAR(255) NULL.
  - No index, no constraint, no FK (debug-only column; not queried at scale).
  - Set point: Celery task entry — `run.celery_task_id = self.request.id`
    AFTER the idempotency check, BEFORE the pending → running transition.
    NULL for rows that fail at broker-enqueue time per AQ1.
  - NOT exposed in any API response (per §2.6 + §4.3).

No backfill — existing rows pre-date Phase 2-v (synchronous capture)
and have ``celery_task_id = NULL`` forever. No data migration.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision: str = "017_preflight_run_celery_task_id"
down_revision: str | None = "016_preflight_aa_menu_node"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column(
        "preflight_runs",
        sa.Column("celery_task_id", sa.String(length=255), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("preflight_runs", "celery_task_id")
