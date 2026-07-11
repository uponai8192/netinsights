"""preflight tables + mapping credential FKs

Revision ID: 010_preflight_runs
Revises: 009_alembic_version_64_chars
Create Date: 2026-05-15

Phase 2-i foundation. Three new tables capture source-platform configuration
in dependency-walkable form for the read-side migration engine:

  - preflight_runs:    one row per preflight invocation
  - preflight_domain:  one row per captured source domain
  - preflight_address: one row per address (domain-default + per-user overrides)

Capture pattern: every entity table stores typed columns for fields we
query / index plus a raw_response JSONB column with the full unmodified API
response (audit trail + recovery if a structured column was missed).

Also extends ``domain_mappings`` with ``source_credential_id`` and
``destination_credential_id`` (nullable; FK to platform_credentials). The
mapping needs to know which credential to authenticate against; without
these columns the preflight router can't resolve the source platform.
Nullable for backward compatibility with existing mappings that pre-date
Phase 2 — the preflight router enforces ``source_credential_id IS NOT NULL``
at request time with a humanized error if missing.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "010_preflight_runs"
down_revision: str | None = "009_alembic_version_64_chars"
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
    bind = op.get_bind()

    preflight_status = postgresql.ENUM(
        "pending",
        "running",
        "completed",
        "failed",
        name="preflight_run_status",
        create_type=False,
    )
    preflight_status.create(bind, checkfirst=False)

    # ---- domain_mappings: add credential FKs --------------------------------
    op.add_column(
        "domain_mappings",
        sa.Column(
            "source_credential_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("platform_credentials.id", ondelete="RESTRICT"),
            nullable=True,
        ),
    )
    op.add_column(
        "domain_mappings",
        sa.Column(
            "destination_credential_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("platform_credentials.id", ondelete="RESTRICT"),
            nullable=True,
        ),
    )
    op.create_index(
        "ix_domain_mappings_tenant_source_credential",
        "domain_mappings",
        ["tenant_id", "source_credential_id"],
    )

    # ---- preflight_runs -----------------------------------------------------
    op.create_table(
        "preflight_runs",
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
        sa.Column("status", preflight_status, nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_message", sa.String(), nullable=True),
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
    op.create_index("ix_preflight_runs_tenant", "preflight_runs", ["tenant_id"])
    op.create_index("ix_preflight_runs_mapping", "preflight_runs", ["mapping_id"])
    _attach_updated_at_trigger("preflight_runs")

    # ---- preflight_domain ---------------------------------------------------
    op.create_table(
        "preflight_domain",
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
        sa.Column("source_domain", sa.String(), nullable=False),
        sa.Column("reseller", sa.String(), nullable=True),
        sa.Column("description", sa.String(), nullable=True),
        sa.Column("email_send_from_address", sa.String(), nullable=True),
        sa.Column("domain_type", sa.String(), nullable=True),
        sa.Column("is_domain_locked", sa.String(), nullable=True),
        sa.Column("single_sign_on_enabled", sa.String(), nullable=True),
        sa.Column("dial_policy", sa.String(), nullable=True),
        sa.Column("language_token", sa.String(), nullable=True),
        sa.Column("time_zone", sa.String(), nullable=True),
        sa.Column("area_code", sa.Integer(), nullable=True),
        sa.Column("caller_id_name", sa.String(), nullable=True),
        sa.Column("caller_id_number", sa.String(), nullable=True),
        sa.Column("caller_id_number_emergency", sa.String(), nullable=True),
        sa.Column("music_on_hold_enabled", sa.String(), nullable=True),
        sa.Column("music_on_hold_randomized_enabled", sa.String(), nullable=True),
        sa.Column("voicemail_transcription_enabled", sa.String(), nullable=True),
        sa.Column("voicemail_user_control_enabled", sa.String(), nullable=True),
        sa.Column("limits_max_users", sa.Integer(), nullable=True),
        sa.Column("limits_max_departments", sa.Integer(), nullable=True),
        sa.Column("limits_max_sites", sa.Integer(), nullable=True),
        sa.Column("limits_max_auto_attendants", sa.Integer(), nullable=True),
        sa.Column("limits_max_call_queues", sa.Integer(), nullable=True),
        sa.Column("limits_max_conferences", sa.Integer(), nullable=True),
        sa.Column("limits_max_active_calls_total", sa.Integer(), nullable=True),
        sa.Column("limits_max_active_calls_offnet", sa.Integer(), nullable=True),
        sa.Column("limits_max_fax_accounts", sa.Integer(), nullable=True),
        sa.Column("max_call_minute", sa.Integer(), nullable=True),
        sa.Column("recording_configuration", sa.String(), nullable=True),
        sa.Column("is_stir_enabled", sa.String(), nullable=True),
        sa.Column("is_ivr_forward_change_blocked", sa.String(), nullable=True),
        sa.Column("music_on_ring_enabled", sa.String(), nullable=True),
        sa.Column("source_emergency_address_id", sa.String(), nullable=True),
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
    op.create_index("ix_preflight_domain_tenant", "preflight_domain", ["tenant_id"])
    op.create_index("ix_preflight_domain_run", "preflight_domain", ["preflight_run_id"])
    _attach_updated_at_trigger("preflight_domain")

    # ---- preflight_address --------------------------------------------------
    op.create_table(
        "preflight_address",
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
        sa.Column("source_emergency_address_id", sa.String(), nullable=False),
        sa.Column("scope", sa.String(), nullable=False),
        sa.Column("source_user_id", sa.String(), nullable=True),
        sa.Column(
            "is_domain_default",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column("address_name", sa.String(), nullable=True),
        sa.Column("caller_name", sa.String(), nullable=True),
        sa.Column("address_line_1", sa.String(), nullable=True),
        sa.Column("address_line_2", sa.String(), nullable=True),
        sa.Column("address_city", sa.String(), nullable=True),
        sa.Column("address_state_province_abbreviation", sa.String(), nullable=True),
        sa.Column("address_postal_code", sa.String(), nullable=True),
        sa.Column("address_country_abbreviation", sa.String(), nullable=True),
        sa.Column("address_location_description", sa.String(), nullable=True),
        sa.Column("carrier", sa.String(), nullable=True),
        sa.Column("ip_address_public", sa.String(), nullable=True),
        sa.Column("address_formatted_pidflo", sa.Text(), nullable=True),
        sa.Column("address_formatted_pretty", sa.String(), nullable=True),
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
        sa.CheckConstraint("scope IN ('domain', 'user')", name="preflight_address_scope_check"),
    )
    op.create_index("ix_preflight_address_tenant", "preflight_address", ["tenant_id"])
    op.create_index("ix_preflight_address_run", "preflight_address", ["preflight_run_id"])
    op.create_index(
        "ix_preflight_address_domain", "preflight_address", ["preflight_domain_id"]
    )
    op.create_index(
        "ix_preflight_address_emergency_id",
        "preflight_address",
        ["source_emergency_address_id"],
    )
    _attach_updated_at_trigger("preflight_address")


def downgrade() -> None:
    _drop_updated_at_trigger("preflight_address")
    op.drop_index("ix_preflight_address_emergency_id", table_name="preflight_address")
    op.drop_index("ix_preflight_address_domain", table_name="preflight_address")
    op.drop_index("ix_preflight_address_run", table_name="preflight_address")
    op.drop_index("ix_preflight_address_tenant", table_name="preflight_address")
    op.drop_table("preflight_address")

    _drop_updated_at_trigger("preflight_domain")
    op.drop_index("ix_preflight_domain_run", table_name="preflight_domain")
    op.drop_index("ix_preflight_domain_tenant", table_name="preflight_domain")
    op.drop_table("preflight_domain")

    _drop_updated_at_trigger("preflight_runs")
    op.drop_index("ix_preflight_runs_mapping", table_name="preflight_runs")
    op.drop_index("ix_preflight_runs_tenant", table_name="preflight_runs")
    op.drop_table("preflight_runs")

    op.execute("DROP TYPE preflight_run_status;")

    op.drop_index("ix_domain_mappings_tenant_source_credential", table_name="domain_mappings")
    op.drop_column("domain_mappings", "destination_credential_id")
    op.drop_column("domain_mappings", "source_credential_id")
