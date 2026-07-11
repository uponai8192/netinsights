"""audit log with append-only enforcement trigger

Revision ID: 005_audit_log
Revises: 002_credentials_and_mappings
Create Date: 2026-05-10

NOTE: This revision's down_revision is temporarily set to
'002_credentials_and_mappings'. When 003_migrations_core and
004_preflight_dryrun_checkpoints land in Phase 1.2 / 1.3, re-point
down_revision to '004_preflight_dryrun_checkpoints' so the chain is
contiguous and audit_log lands last per DATA_MODEL.md § 5.

The notifications table (also part of DATA_MODEL.md § 5's
"005_audit_and_notifications" revision) is out of scope for Phase 1.1 and
will either be appended here or split into a sibling revision in Phase 2.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "005_audit_log"
down_revision: str | None = "002_credentials_and_mappings"
branch_labels: str | None = None
depends_on: str | None = None


AUDIT_LOG_IMMUTABLE_FN = """
CREATE OR REPLACE FUNCTION audit_log_immutable()
RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'audit_log is append-only: % is not permitted', TG_OP
        USING ERRCODE = 'check_violation';
END;
$$ LANGUAGE plpgsql;
"""

AUDIT_LOG_IMMUTABLE_TRIGGER = """
CREATE TRIGGER trg_audit_log_immutable
BEFORE UPDATE OR DELETE ON audit_log
FOR EACH ROW
EXECUTE FUNCTION audit_log_immutable();
"""


def upgrade() -> None:
    op.create_table(
        "audit_log",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "tenant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "actor_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("actor_role", sa.String(), nullable=True),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("target_type", sa.String(), nullable=True),
        sa.Column("target_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("before_value", postgresql.JSONB(), nullable=True),
        sa.Column("after_value", postgresql.JSONB(), nullable=True),
        sa.Column(
            "metadata",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("ip_address", postgresql.INET(), nullable=True),
        sa.Column("user_agent", sa.String(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )

    op.create_index("ix_audit_log_tenant_id", "audit_log", ["tenant_id"])
    op.create_index("ix_audit_log_actor_user_id", "audit_log", ["actor_user_id"])
    op.create_index("ix_audit_log_action", "audit_log", ["action"])
    op.execute(
        "CREATE INDEX ix_audit_log_created_at_brin "
        "ON audit_log USING BRIN (created_at);"
    )
    op.execute(
        "CREATE INDEX ix_audit_log_tenant_created_at "
        "ON audit_log (tenant_id, created_at DESC);"
    )

    op.execute(AUDIT_LOG_IMMUTABLE_FN)
    op.execute(AUDIT_LOG_IMMUTABLE_TRIGGER)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_audit_log_immutable ON audit_log;")
    op.execute("DROP FUNCTION IF EXISTS audit_log_immutable();")

    op.execute("DROP INDEX IF EXISTS ix_audit_log_tenant_created_at;")
    op.execute("DROP INDEX IF EXISTS ix_audit_log_created_at_brin;")
    op.drop_index("ix_audit_log_action", table_name="audit_log")
    op.drop_index("ix_audit_log_actor_user_id", table_name="audit_log")
    op.drop_index("ix_audit_log_tenant_id", table_name="audit_log")
    op.drop_table("audit_log")
