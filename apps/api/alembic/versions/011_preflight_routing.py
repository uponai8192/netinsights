"""preflight routing entities + warnings column

Revision ID: 011_preflight_routing
Revises: 010_preflight_runs
Create Date: 2026-05-15

Phase 2-ii. Four new capture tables on top of the 2-i foundation:

  - preflight_time_frame      one row per time-frame definition
  - preflight_time_range      child rows of preflight_time_frame
                              (one row per 1:N day/time window)
  - preflight_phone_number    one row per DID owned by the domain
  - preflight_dial_rule       one row per dial-plan rule

Also extends ``preflight_runs`` with a ``warnings`` JSONB column. Phase 2-ii
introduces non-fatal alignment anomalies (e.g., dial rule references a DID
the domain doesn't own) that the run must record without failing.

Capture pattern unchanged from 2-i: structured columns for queryable fields,
``raw_response`` JSONB for the full unmodified API response.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "011_preflight_routing"
down_revision: str | None = "010_preflight_runs"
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
    # ---- preflight_runs: add warnings column --------------------------------
    op.add_column(
        "preflight_runs",
        sa.Column(
            "warnings",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )

    # ---- preflight_time_frame -----------------------------------------------
    op.create_table(
        "preflight_time_frame",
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
        sa.Column("source_domain", sa.String(), nullable=False),
        sa.Column("time_frame", sa.String(), nullable=False),
        sa.Column("owner", sa.String(), nullable=True),
        sa.Column("description", sa.String(), nullable=True),
        sa.Column("order", sa.Integer(), nullable=True),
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
    op.create_index("ix_preflight_time_frame_tenant", "preflight_time_frame", ["tenant_id"])
    op.create_index("ix_preflight_time_frame_run", "preflight_time_frame", ["preflight_run_id"])
    op.create_index(
        "ix_preflight_time_frame_domain", "preflight_time_frame", ["preflight_domain_id"]
    )
    _attach_updated_at_trigger("preflight_time_frame")

    # ---- preflight_time_range -----------------------------------------------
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
        # day-of-week-number arrives as either an integer (1-7) or the
        # wildcard string "*" per the live API; the structured column stays
        # text so we capture either form verbatim.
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

    # ---- preflight_phone_number ---------------------------------------------
    op.create_table(
        "preflight_phone_number",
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
        sa.Column("source_domain", sa.String(), nullable=False),
        sa.Column("phonenumber", sa.String(), nullable=False),
        sa.Column("dest_user", sa.String(), nullable=True),
        sa.Column("dest_type", sa.String(), nullable=True),
        sa.Column("dial_policy", sa.String(), nullable=True),
        sa.Column("dial_translation", sa.String(), nullable=True),
        sa.Column("dial_rule_application", sa.String(), nullable=True),
        sa.Column("dial_rule_parameter", sa.String(), nullable=True),
        sa.Column("dial_rule_description", sa.String(), nullable=True),
        sa.Column("enable", sa.String(), nullable=True),
        sa.Column("notes", sa.String(), nullable=True),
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
    op.create_index("ix_preflight_phone_number_tenant", "preflight_phone_number", ["tenant_id"])
    op.create_index("ix_preflight_phone_number_run", "preflight_phone_number", ["preflight_run_id"])
    op.create_index(
        "ix_preflight_phone_number_domain",
        "preflight_phone_number",
        ["preflight_domain_id"],
    )
    op.create_index(
        "ix_preflight_phone_number_phonenumber",
        "preflight_phone_number",
        ["phonenumber"],
    )
    _attach_updated_at_trigger("preflight_phone_number")

    # ---- preflight_dial_rule ------------------------------------------------
    op.create_table(
        "preflight_dial_rule",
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
        sa.Column("source_domain", sa.String(), nullable=False),
        # The base64-encoded dial-rule identifier the API returns.
        sa.Column("source_dialrule_id", sa.String(), nullable=False),
        sa.Column("dial_plan", sa.String(), nullable=True),
        sa.Column("dial_rule_description", sa.String(), nullable=True),
        sa.Column("dial_rule_matching_from_user", sa.String(), nullable=True),
        sa.Column("dial_rule_matching_request_user", sa.String(), nullable=True),
        sa.Column("dial_rule_matching_to_user", sa.String(), nullable=True),
        sa.Column("dial_rule_matching_to_host", sa.String(), nullable=True),
        sa.Column("dial_rule_matching_to_uri", sa.String(), nullable=True),
        sa.Column("dial_rule_application", sa.String(), nullable=True),
        sa.Column("dial_rule_parameter", sa.String(), nullable=True),
        sa.Column("dial_rule_translation_destination_user", sa.String(), nullable=True),
        sa.Column("dial_rule_translation_destination_host", sa.String(), nullable=True),
        sa.Column("dial_rule_translation_source_name", sa.String(), nullable=True),
        sa.Column("dial_rule_translation_source_user", sa.String(), nullable=True),
        sa.Column("dial_rule_translation_source_host", sa.String(), nullable=True),
        sa.Column("dial_rule_responder", sa.String(), nullable=True),
        sa.Column("priority", sa.Integer(), nullable=True),
        sa.Column("time_frame", sa.String(), nullable=True),
        sa.Column("enable", sa.String(), nullable=True),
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
        sa.UniqueConstraint(
            "preflight_run_id",
            "source_dialrule_id",
            name="uq_preflight_dial_rule_run_dialrule",
        ),
    )
    op.create_index("ix_preflight_dial_rule_tenant", "preflight_dial_rule", ["tenant_id"])
    op.create_index("ix_preflight_dial_rule_run", "preflight_dial_rule", ["preflight_run_id"])
    op.create_index(
        "ix_preflight_dial_rule_domain",
        "preflight_dial_rule",
        ["preflight_domain_id"],
    )
    _attach_updated_at_trigger("preflight_dial_rule")


def downgrade() -> None:
    _drop_updated_at_trigger("preflight_dial_rule")
    op.drop_index("ix_preflight_dial_rule_domain", table_name="preflight_dial_rule")
    op.drop_index("ix_preflight_dial_rule_run", table_name="preflight_dial_rule")
    op.drop_index("ix_preflight_dial_rule_tenant", table_name="preflight_dial_rule")
    op.drop_table("preflight_dial_rule")

    _drop_updated_at_trigger("preflight_phone_number")
    op.drop_index("ix_preflight_phone_number_phonenumber", table_name="preflight_phone_number")
    op.drop_index("ix_preflight_phone_number_domain", table_name="preflight_phone_number")
    op.drop_index("ix_preflight_phone_number_run", table_name="preflight_phone_number")
    op.drop_index("ix_preflight_phone_number_tenant", table_name="preflight_phone_number")
    op.drop_table("preflight_phone_number")

    _drop_updated_at_trigger("preflight_time_range")
    op.drop_index("ix_preflight_time_range_frame", table_name="preflight_time_range")
    op.drop_index("ix_preflight_time_range_run", table_name="preflight_time_range")
    op.drop_index("ix_preflight_time_range_tenant", table_name="preflight_time_range")
    op.drop_table("preflight_time_range")

    _drop_updated_at_trigger("preflight_time_frame")
    op.drop_index("ix_preflight_time_frame_domain", table_name="preflight_time_frame")
    op.drop_index("ix_preflight_time_frame_run", table_name="preflight_time_frame")
    op.drop_index("ix_preflight_time_frame_tenant", table_name="preflight_time_frame")
    op.drop_table("preflight_time_frame")

    op.drop_column("preflight_runs", "warnings")
