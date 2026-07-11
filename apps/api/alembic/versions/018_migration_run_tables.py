"""migration_runs + migration_id_mapping tables (Phase 3-MVP)

Revision ID: 018_migration_run_tables
Revises: 017_preflight_run_celery_task_id
Create Date: 2026-05-20

Phase 3-MVP: write foundation. Two new tables:

  - migration_runs — one row per source→destination migration
    invocation. Distinct from preflight_runs (read-only capture);
    migration runs carry write + idempotency state. preflight_run_id
    is NOT NULL per Section 1 D12 LOCKED — the writer reads ALL
    source entity data from that preflight run's captured
    preflight_* tables.

  - migration_id_mapping — source-entity-id → destination-entity-id
    correspondence per migration run. UNIQUE (run, entity_type,
    entity_id) supports the D4 read-first idempotency lookup. Rows
    are immutable once written (created_at only; no updated_at, no
    trigger).

Discipline 19: ORM mixin patterns (IdMixin, TimestampMixin,
TenantMixin) are NOT imported here. id + tenant_id + timestamps are
declared inline as a frozen snapshot. The ORM may evolve; this
migration is the historical record.

No data migration (new tables only). Downgrade drops both tables.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "018_migration_run_tables"
down_revision: str | None = "017_preflight_run_celery_task_id"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    # ----- migration_runs ---------------------------------------------------
    op.create_table(
        "migration_runs",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "tenant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "mapping_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("domain_mappings.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "preflight_run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("preflight_runs.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_message", sa.String(), nullable=True),
        sa.Column(
            "warnings",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("report", postgresql.JSONB(), nullable=True),
        # Discipline 19: timestamps declared inline.
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("ix_migration_runs_tenant_id", "migration_runs", ["tenant_id"])
    op.create_index("ix_migration_runs_mapping_id", "migration_runs", ["mapping_id"])
    op.create_index(
        "ix_migration_runs_preflight_run_id",
        "migration_runs",
        ["preflight_run_id"],
    )
    op.execute(
        """
        CREATE TRIGGER trg_migration_runs_set_updated_at
        BEFORE UPDATE ON migration_runs
        FOR EACH ROW
        EXECUTE FUNCTION trigger_set_updated_at();
        """
    )

    # ----- migration_id_mapping ---------------------------------------------
    op.create_table(
        "migration_id_mapping",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "tenant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "migration_run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("migration_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source_entity_type", sa.String(), nullable=False),
        sa.Column("source_entity_id", sa.String(), nullable=False),
        sa.Column("destination_entity_id", sa.String(), nullable=False),
        sa.Column("idempotency_action", sa.String(), nullable=False),
        # Mappings are immutable once written — created_at only, no
        # updated_at, no trigger (Section 1 §1.3).
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "migration_run_id",
            "source_entity_type",
            "source_entity_id",
            name="uq_migration_id_mapping_run_entity",
        ),
    )
    op.create_index(
        "ix_migration_id_mapping_tenant_id",
        "migration_id_mapping",
        ["tenant_id"],
    )
    op.create_index(
        "ix_migration_id_mapping_run_id",
        "migration_id_mapping",
        ["migration_run_id"],
    )
    # Explicit composite lookup index for the D4 read-first
    # idempotency query (same column tuple as the UNIQUE constraint;
    # named distinctly for the query planner + clarity).
    op.create_index(
        "ix_migration_id_mapping_lookup",
        "migration_id_mapping",
        ["migration_run_id", "source_entity_type", "source_entity_id"],
    )


def downgrade() -> None:
    op.drop_table("migration_id_mapping")
    op.execute("DROP TRIGGER IF EXISTS trg_migration_runs_set_updated_at ON migration_runs;")
    op.drop_table("migration_runs")
