"""preflight_call_queue_agent.queue_list INTEGER -> VARCHAR

Revision ID: 019_queue_list_to_str
Revises: 018_migration_run_tables
Create Date: 2026-05-21

myvoip.mv surfaced an agent belonging to multiple queues: the bulk
``/domains/{d}/agents`` endpoint returns ``queue_list`` as a
comma-separated string ("2000,2001") for such an agent, not an
integer. Widen the column to VARCHAR so the captured value is stored
losslessly. Existing integer rows are cast to their text form.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision: str = "019_queue_list_to_str"
down_revision: str | None = "018_migration_run_tables"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.alter_column(
        "preflight_call_queue_agent",
        "queue_list",
        existing_type=sa.Integer(),
        type_=sa.String(),
        existing_nullable=True,
        postgresql_using="queue_list::varchar",
    )


def downgrade() -> None:
    op.alter_column(
        "preflight_call_queue_agent",
        "queue_list",
        existing_type=sa.String(),
        type_=sa.Integer(),
        existing_nullable=True,
        postgresql_using="queue_list::integer",
    )
