"""preflight_call_queue_agent.login_username nullable

Revision ID: 022_agent_login_optional
Revises: 021_source_cred_default_mapping
Create Date: 2026-05-24

NetSapiens v2's /domains/{d}/agents endpoint returns mixed rows: real
agent records (SIP users in the queue, have login-username) AND
"offnet" entries (external phone numbers in the queue's call list, no
login-username). The original NOT NULL constraint assumed every row
was a real agent. Live-surfaced on prod by myvoip.mv 2026-05-24: an
offnet record crashed preflight at the inbound Pydantic boundary with
"Field required: login-username".

Widen the column to nullable so offnet entries are captured for audit;
the Phase 3 writer differentiates them at write time (offnet goes to
the queue dial-list, not the agent roster).
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision: str = "022_agent_login_optional"
down_revision: str | None = "021_source_cred_default_mapping"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.alter_column(
        "preflight_call_queue_agent",
        "login_username",
        existing_type=sa.String(),
        nullable=True,
    )


def downgrade() -> None:
    # Down-migration would fail if any captured offnet rows exist with
    # NULL login_username — they'd violate the restored NOT NULL.
    # Operator-driven cleanup required first; not auto-deleting rows.
    op.alter_column(
        "preflight_call_queue_agent",
        "login_username",
        existing_type=sa.String(),
        nullable=False,
    )
