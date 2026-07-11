"""preflight auto-attendant menu node (Phase 2-iii.5)

Revision ID: 016_preflight_aa_menu_node
Revises: 015_preflight_address_reference
Create Date: 2026-05-19

Phase 2-iii.5: AA recursive menu-tree capture. New table
preflight_auto_attendant_menu_node holds one row per captured menu node
(tree of AA prompts). Self-FK on parent_auto_attendant_menu_node_id
expresses tree linkage. See apps/api/scripts/2iii5_plan_section1.md
(LOCKED Round 4) D7 for the schema rationale.

Discipline 19: ORM mixin patterns (IdMixin, TimestampMixin, TenantMixin)
are NOT imported here. created_at + updated_at + id + tenant_id are
declared inline as a frozen snapshot. The ORM may evolve; this migration
is the historical record.

No data migration (new table only). Downgrade drops the table.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "016_preflight_aa_menu_node"
down_revision: str | None = "015_preflight_address_reference"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "preflight_auto_attendant_menu_node",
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
            "preflight_auto_attendant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("preflight_auto_attendant.id", ondelete="CASCADE"),
            nullable=False,
        ),
        # Self-FK for tree linkage (R2-M1 / HIGH #2). CASCADE: deleting a
        # parent menu node deletes its entire subtree. Exercised by the
        # Cat I CASCADE smoke test in tests/test_preflight_models.py.
        sa.Column(
            "parent_auto_attendant_menu_node_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "preflight_auto_attendant_menu_node.id",
                ondelete="CASCADE",
            ),
            nullable=True,
        ),
        sa.Column("parent_option_key", sa.String(), nullable=True),
        # Identity
        sa.Column("source_user_ext", sa.String(), nullable=False),
        sa.Column("prompt_id", sa.String(), nullable=False),
        sa.Column("time_frame", sa.String(), nullable=True),
        # Denormalized depth (R2-L8)
        sa.Column("depth", sa.Integer(), nullable=False),
        # Behavior flags (typed VARCHAR per MEDIUM #7)
        sa.Column("flag_3digit_dial", sa.String(), nullable=True),
        sa.Column("flag_4digit_dial", sa.String(), nullable=True),
        sa.Column("flag_5digit_dial", sa.String(), nullable=True),
        sa.Column("flag_no_key_press", sa.String(), nullable=True),
        sa.Column("flag_unassigned_key_press", sa.String(), nullable=True),
        # Audio block — typed columns per D7
        sa.Column("audio_filename", sa.String(), nullable=True),
        # NUMERIC per R2-L5
        sa.Column("audio_duration_seconds", sa.Numeric(), nullable=True),
        # VARCHAR per R2-L4 (preserves raw "256.14 KB" encoding)
        sa.Column("audio_size_kilobytes", sa.String(), nullable=True),
        sa.Column(
            "audio_created_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.Column("audio_file_access_url", sa.Text(), nullable=True),
        sa.Column("audio_script_text", sa.Text(), nullable=True),
        sa.Column("audio_source", sa.String(), nullable=True),
        sa.Column("tts_voice_id", sa.String(), nullable=True),
        sa.Column("tts_language", sa.String(), nullable=True),
        sa.Column(
            "options",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("raw_response", postgresql.JSONB(), nullable=False),
        sa.Column(
            "captured_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        # Discipline 19: timestamps declared inline (parallel to 015).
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
        sa.UniqueConstraint(
            "preflight_run_id",
            "source_user_ext",
            "prompt_id",
            # Naming convention auto-prepends
            # uq_preflight_auto_attendant_menu_node_.
            name="run_user_prompt",
        ),
    )

    # tenant_id index (matches the TenantMixin index=True pattern;
    # explicit here for the migration's frozen snapshot).
    op.create_index(
        "ix_preflight_auto_attendant_menu_node_tenant_id",
        "preflight_auto_attendant_menu_node",
        ["tenant_id"],
    )
    op.create_index(
        "ix_preflight_auto_attendant_menu_node_run",
        "preflight_auto_attendant_menu_node",
        ["preflight_run_id"],
    )
    op.create_index(
        "ix_preflight_auto_attendant_menu_node_aa",
        "preflight_auto_attendant_menu_node",
        ["preflight_auto_attendant_id"],
    )
    op.create_index(
        "ix_preflight_auto_attendant_menu_node_parent",
        "preflight_auto_attendant_menu_node",
        ["parent_auto_attendant_menu_node_id"],
    )

    # Attach updated_at trigger (matches Phase 2-iv preflight_phone /
    # preflight_user_device pattern; preflight_address_reference (015)
    # intentionally omitted the trigger as rows are conceptually
    # immutable post-derivation. Menu nodes follow the older pattern
    # for consistency with siblings like preflight_auto_attendant.
    op.execute(
        """
        CREATE TRIGGER trg_preflight_auto_attendant_menu_node_set_updated_at
        BEFORE UPDATE ON preflight_auto_attendant_menu_node
        FOR EACH ROW
        EXECUTE FUNCTION trigger_set_updated_at();
        """
    )


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER IF EXISTS trg_preflight_auto_attendant_menu_node_set_updated_at "
        "ON preflight_auto_attendant_menu_node;"
    )
    op.drop_index(
        "ix_preflight_auto_attendant_menu_node_parent",
        table_name="preflight_auto_attendant_menu_node",
    )
    op.drop_index(
        "ix_preflight_auto_attendant_menu_node_aa",
        table_name="preflight_auto_attendant_menu_node",
    )
    op.drop_index(
        "ix_preflight_auto_attendant_menu_node_run",
        table_name="preflight_auto_attendant_menu_node",
    )
    op.drop_index(
        "ix_preflight_auto_attendant_menu_node_tenant_id",
        table_name="preflight_auto_attendant_menu_node",
    )
    op.drop_table("preflight_auto_attendant_menu_node")
