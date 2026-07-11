"""preflight address reference (2-iv.2)

Revision ID: 015_preflight_address_reference
Revises: 014_preflight_device_capture
Create Date: 2026-05-18

Phase 2-iv.2: separates address payload (preflight_address) from
scope reference (new preflight_address_reference table). See
2iv2_plan_section1.md D2/D3/D4 for the architecture.

Discipline 19: scope/entity-type/null-contract values are frozen
inline as a literal SQL string below. If the live constants in
app/models/preflight_address_reference.py evolve, a future migration
captures the new state — this migration's literal does NOT change.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "015_preflight_address_reference"
down_revision: str | None = "014_preflight_device_capture"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    # 1. ALTER preflight_address.scope to nullable (per D2).
    op.alter_column(
        "preflight_address",
        "scope",
        existing_type=sa.String(),
        nullable=True,
    )

    # 2. CREATE TABLE preflight_address_reference (per D3).
    op.create_table(
        "preflight_address_reference",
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
            "preflight_run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("preflight_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "preflight_domain_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("preflight_domain.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "preflight_address_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("preflight_address.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source_emergency_address_id", sa.String(), nullable=False),
        sa.Column("reference_scope", sa.String(), nullable=False),
        sa.Column("referencing_entity_type", sa.String(), nullable=False),
        sa.Column("source_user_ext", sa.String(), nullable=True),
        sa.Column("source_device_id", sa.String(), nullable=True),
        # Discipline 19: created_at + updated_at declared inline in the
        # migration as a frozen snapshot. The ORM model uses TimestampMixin
        # for evolution-tracking; the migration is the historical record.
        # This duplication is intentional — alembic doesn't see Python
        # mixins, and the live mixin may change shape over time without
        # invalidating shipped migrations.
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
        sa.CheckConstraint(
            # Discipline 19: frozen literal — full row-shape contract per D4.
            "(reference_scope = 'domain' "
            " AND referencing_entity_type = 'domain' "
            " AND source_user_ext IS NULL "
            " AND source_device_id IS NULL) "
            "OR (reference_scope = 'user' "
            " AND referencing_entity_type = 'user' "
            " AND source_user_ext IS NOT NULL "
            " AND source_device_id IS NULL) "
            "OR (reference_scope = 'device' "
            " AND referencing_entity_type = 'user_device' "
            " AND source_user_ext IS NOT NULL "
            " AND source_device_id IS NOT NULL) "
            "OR (reference_scope = 'caller_id' "
            " AND referencing_entity_type = 'caller_id_endpoint' "
            " AND source_user_ext IS NULL "
            " AND source_device_id IS NULL) "
            "OR (reference_scope = 'orphan' "
            " AND referencing_entity_type = 'none' "
            " AND source_user_ext IS NULL "
            " AND source_device_id IS NULL)",
            # constraint_name only — naming convention auto-prepends
            # ck_preflight_address_reference_. Final DB name:
            # ck_preflight_address_reference_row_shape_check.
            name="row_shape_check",
        ),
    )

    op.create_index(
        "ix_preflight_address_reference_tenant",
        "preflight_address_reference",
        ["tenant_id"],
    )
    op.create_index(
        "uq_preflight_address_reference_run_id_scope_user_device",
        "preflight_address_reference",
        [
            "preflight_run_id",
            "source_emergency_address_id",
            "reference_scope",
            "source_user_ext",
            "source_device_id",
        ],
        unique=True,
        postgresql_nulls_not_distinct=True,
    )
    op.create_index(
        "ix_preflight_address_reference_run_source_id",
        "preflight_address_reference",
        ["preflight_run_id", "source_emergency_address_id"],
    )
    op.create_index(
        "ix_preflight_address_reference_scope",
        "preflight_address_reference",
        ["preflight_run_id", "reference_scope"],
    )
    op.create_index(
        "ix_preflight_address_reference_address",
        "preflight_address_reference",
        ["preflight_address_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_preflight_address_reference_address",
        table_name="preflight_address_reference",
    )
    op.drop_index(
        "ix_preflight_address_reference_scope",
        table_name="preflight_address_reference",
    )
    op.drop_index(
        "ix_preflight_address_reference_run_source_id",
        table_name="preflight_address_reference",
    )
    op.drop_index(
        "uq_preflight_address_reference_run_id_scope_user_device",
        table_name="preflight_address_reference",
    )
    op.drop_index(
        "ix_preflight_address_reference_tenant",
        table_name="preflight_address_reference",
    )
    op.drop_constraint(
        "row_shape_check",
        "preflight_address_reference",
        type_="check",
    )
    op.drop_table("preflight_address_reference")

    # Re-tighten preflight_address.scope to NOT NULL. WILL FAIL if any
    # captured rows have NULL scope (i.e., if 2-iv.2 has produced data).
    # Safe to downgrade only before 2-iv.2 captures any addresses. To
    # downgrade after capture: DELETE/UPDATE the NULL-scope rows first.
    #
    # Production rollback runbook: this migration is one-way under any
    # active dev/prod environment that has run a preflight under 2-iv.2.
    # Rollback requires the SQL prep step `UPDATE preflight_address SET
    # scope = 'domain' WHERE scope IS NULL AND is_domain_default = true;
    # UPDATE preflight_address SET scope = 'user' WHERE scope IS NULL
    # AND is_domain_default = false;` (or DELETE the NULL rows entirely
    # if the data is reproducible by re-running capture under 014).
    op.alter_column(
        "preflight_address",
        "scope",
        existing_type=sa.String(),
        nullable=False,
    )
