"""preflight time-frame schema corrections (2-ii.5)

Revision ID: 012_preflight_timeframe_shapes
Revises: 011_preflight_routing
Create Date: 2026-05-16

Phase 2-ii.5: corrective sub-phase. Phase 2-ii's TimeRange capture
shipped with aliases that did not match real NetSapiens API field
names — every structured column on ``preflight_time_range`` would have
landed NULL on real data; only ``raw_response`` JSONB carried content.
The bug only surfaced during 2-iii reconnaissance via sample-row
column inspection (rowcount-only verification missed it).

Live recon also revealed the real entity shapes for ``timeframe-type``:
  - ``always``        sparse list-record, no nested schedule data
  - ``days-of-week``  nested ``timeframe-days-of-week-array`` with
                      per-day begin/end window pairs + recurrence metadata

There is no ``recurring`` type in real probe data — the Phase 2-ii
``TimeRange`` model was modeled against an obsolete probe shape that
the live API no longer returns. This migration:

  - drops ``preflight_time_range`` (never held real data)
  - restructures ``preflight_time_frame`` to align with the real
    list-endpoint shape (rename ``time_frame`` → ``timeframe_name``,
    add ``timeframe_type`` discriminator + ``timeframe_id`` + ``user``
    + ``end_on``; drop ``owner`` / ``order`` / ``description`` which
    don't exist in real data)
  - adds ``preflight_time_frame_days_of_week`` for the nested array

See ``docs/HANDOFF.md`` "Entity-type discriminators" and
"Verification methodology: row count + sample-row column inspection."
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "012_preflight_timeframe_shapes"
down_revision: str | None = "011_preflight_routing"
branch_labels: str | None = None
depends_on: str | None = None


def _attach_updated_at_trigger(table: str) -> None:
    op.execute(
        f"""
        CREATE TRIGGER trg_{table}_set_updated_at
        BEFORE UPDATE ON {table}
        FOR EACH ROW
        EXECUTE FUNCTION trigger_set_updated_at();
        """
    )


def _drop_updated_at_trigger(table: str) -> None:
    op.execute(f"DROP TRIGGER IF EXISTS trg_{table}_set_updated_at ON {table};")


def upgrade() -> None:
    # ---- drop preflight_time_range (never held real data) -----------------
    _drop_updated_at_trigger("preflight_time_range")
    op.drop_index("ix_preflight_time_range_frame", table_name="preflight_time_range")
    op.drop_index("ix_preflight_time_range_run", table_name="preflight_time_range")
    op.drop_index("ix_preflight_time_range_tenant", table_name="preflight_time_range")
    op.drop_table("preflight_time_range")

    # ---- restructure preflight_time_frame to match real list-endpoint shape
    # Rename time_frame → timeframe_name (real API key)
    op.alter_column(
        "preflight_time_frame",
        "time_frame",
        new_column_name="timeframe_name",
    )
    # Add the discriminator + the fields that real data carries
    op.add_column(
        "preflight_time_frame",
        sa.Column("timeframe_type", sa.String(), nullable=True),
    )
    op.add_column(
        "preflight_time_frame",
        sa.Column("timeframe_id", sa.String(), nullable=True),
    )
    # ``user`` arrives as "*" for domain-default frames
    op.add_column(
        "preflight_time_frame",
        sa.Column("user", sa.String(), nullable=True),
    )
    # ``end_on`` is the one inconsistently-cased field on this entity
    # (underscored where every sibling is kebab-case). Banked in HANDOFF.
    op.add_column(
        "preflight_time_frame",
        sa.Column("end_on", sa.String(), nullable=True),
    )
    # Drop columns that don't exist in real data
    op.drop_column("preflight_time_frame", "owner")
    op.drop_column("preflight_time_frame", "order")
    op.drop_column("preflight_time_frame", "description")

    # ---- preflight_time_frame_days_of_week --------------------------------
    # One row per entry in the parent's ``timeframe-days-of-week-array``.
    # 14 day-time-pair columns (sun..sat × begin-1/end-1/begin-2/end-2),
    # 8 recurrence-* columns, expiry, observance, raw_response.
    op.create_table(
        "preflight_time_frame_days_of_week",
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
            "preflight_time_frame_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("preflight_time_frame.id", ondelete="CASCADE"),
            nullable=False,
        ),
        # Inner entry metadata
        sa.Column("source_timeframe_id", sa.String(), nullable=True),
        sa.Column("domain", sa.String(), nullable=True),
        sa.Column("ordinal_order", sa.Integer(), nullable=True),
        # 14 day-time-pair columns
        sa.Column("timeframe_weekly_sunday_begin_time_1", sa.String(), nullable=True),
        sa.Column("timeframe_weekly_sunday_end_time_1", sa.String(), nullable=True),
        sa.Column("timeframe_weekly_sunday_begin_time_2", sa.String(), nullable=True),
        sa.Column("timeframe_weekly_sunday_end_time_2", sa.String(), nullable=True),
        sa.Column("timeframe_weekly_monday_begin_time_1", sa.String(), nullable=True),
        sa.Column("timeframe_weekly_monday_end_time_1", sa.String(), nullable=True),
        sa.Column("timeframe_weekly_monday_begin_time_2", sa.String(), nullable=True),
        sa.Column("timeframe_weekly_monday_end_time_2", sa.String(), nullable=True),
        sa.Column("timeframe_weekly_tuesday_begin_time_1", sa.String(), nullable=True),
        sa.Column("timeframe_weekly_tuesday_end_time_1", sa.String(), nullable=True),
        sa.Column("timeframe_weekly_tuesday_begin_time_2", sa.String(), nullable=True),
        sa.Column("timeframe_weekly_tuesday_end_time_2", sa.String(), nullable=True),
        sa.Column("timeframe_weekly_wednesday_begin_time_1", sa.String(), nullable=True),
        sa.Column("timeframe_weekly_wednesday_end_time_1", sa.String(), nullable=True),
        sa.Column("timeframe_weekly_wednesday_begin_time_2", sa.String(), nullable=True),
        sa.Column("timeframe_weekly_wednesday_end_time_2", sa.String(), nullable=True),
        sa.Column("timeframe_weekly_thursday_begin_time_1", sa.String(), nullable=True),
        sa.Column("timeframe_weekly_thursday_end_time_1", sa.String(), nullable=True),
        sa.Column("timeframe_weekly_thursday_begin_time_2", sa.String(), nullable=True),
        sa.Column("timeframe_weekly_thursday_end_time_2", sa.String(), nullable=True),
        sa.Column("timeframe_weekly_friday_begin_time_1", sa.String(), nullable=True),
        sa.Column("timeframe_weekly_friday_end_time_1", sa.String(), nullable=True),
        sa.Column("timeframe_weekly_friday_begin_time_2", sa.String(), nullable=True),
        sa.Column("timeframe_weekly_friday_end_time_2", sa.String(), nullable=True),
        sa.Column("timeframe_weekly_saturday_begin_time_1", sa.String(), nullable=True),
        sa.Column("timeframe_weekly_saturday_end_time_1", sa.String(), nullable=True),
        sa.Column("timeframe_weekly_saturday_begin_time_2", sa.String(), nullable=True),
        sa.Column("timeframe_weekly_saturday_end_time_2", sa.String(), nullable=True),
        # 8 recurrence-* columns + expiry + observance
        sa.Column("timeframe_recurrence_begin_date", sa.String(), nullable=True),
        sa.Column("timeframe_recurrence_type", sa.String(), nullable=True),
        sa.Column("timeframe_recurrence_custom_interval_count", sa.String(), nullable=True),
        sa.Column("timeframe_recurrence_custom_interval", sa.String(), nullable=True),
        sa.Column("timeframe_recurrence_custom_interval_option", sa.String(), nullable=True),
        sa.Column("timeframe_recurrence_end_option", sa.String(), nullable=True),
        sa.Column("timeframe_recurrence_end_date", sa.String(), nullable=True),
        sa.Column("timeframe_expiry_datetime", sa.String(), nullable=True),
        sa.Column(
            "timeframe_next_observance_datetime",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        # Audit trail
        sa.Column("raw_response", postgresql.JSONB(), nullable=False),
        sa.Column(
            "captured_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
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
    op.create_index(
        "ix_preflight_time_frame_days_of_week_tenant",
        "preflight_time_frame_days_of_week",
        ["tenant_id"],
    )
    op.create_index(
        "ix_preflight_time_frame_days_of_week_run",
        "preflight_time_frame_days_of_week",
        ["preflight_run_id"],
    )
    op.create_index(
        "ix_preflight_time_frame_days_of_week_frame",
        "preflight_time_frame_days_of_week",
        ["preflight_time_frame_id"],
    )
    _attach_updated_at_trigger("preflight_time_frame_days_of_week")


def downgrade() -> None:
    # Reverse: drop new table, restore old preflight_time_frame columns,
    # re-create preflight_time_range with its original 011 schema.
    _drop_updated_at_trigger("preflight_time_frame_days_of_week")
    op.drop_index(
        "ix_preflight_time_frame_days_of_week_frame",
        table_name="preflight_time_frame_days_of_week",
    )
    op.drop_index(
        "ix_preflight_time_frame_days_of_week_run",
        table_name="preflight_time_frame_days_of_week",
    )
    op.drop_index(
        "ix_preflight_time_frame_days_of_week_tenant",
        table_name="preflight_time_frame_days_of_week",
    )
    op.drop_table("preflight_time_frame_days_of_week")

    # Restore the 011-era columns on preflight_time_frame
    op.add_column("preflight_time_frame", sa.Column("description", sa.String(), nullable=True))
    op.add_column("preflight_time_frame", sa.Column("order", sa.Integer(), nullable=True))
    op.add_column("preflight_time_frame", sa.Column("owner", sa.String(), nullable=True))
    op.drop_column("preflight_time_frame", "end_on")
    op.drop_column("preflight_time_frame", "user")
    op.drop_column("preflight_time_frame", "timeframe_id")
    op.drop_column("preflight_time_frame", "timeframe_type")
    op.alter_column(
        "preflight_time_frame",
        "timeframe_name",
        new_column_name="time_frame",
    )

    # Re-create preflight_time_range with its original 011 schema
    op.create_table(
        "preflight_time_range",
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
            "preflight_time_frame_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("preflight_time_frame.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("day_of_week_number", sa.String(), nullable=True),
        sa.Column("time_begins", sa.String(), nullable=True),
        sa.Column("time_ends", sa.String(), nullable=True),
        sa.Column("date_begins", sa.String(), nullable=True),
        sa.Column("date_ends", sa.String(), nullable=True),
        sa.Column("invert_match", sa.String(), nullable=True),
        sa.Column("raw_response", postgresql.JSONB(), nullable=False),
        sa.Column(
            "captured_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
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
    op.create_index("ix_preflight_time_range_tenant", "preflight_time_range", ["tenant_id"])
    op.create_index("ix_preflight_time_range_run", "preflight_time_range", ["preflight_run_id"])
    op.create_index(
        "ix_preflight_time_range_frame",
        "preflight_time_range",
        ["preflight_time_frame_id"],
    )
    _attach_updated_at_trigger("preflight_time_range")
