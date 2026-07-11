"""preflight user capture (2-iii)

Revision ID: 013_preflight_user_capture
Revises: 012_preflight_timeframe_shapes
Create Date: 2026-05-16

Phase 2-iii: unified User capture across all NetSapiens service-code
variants (standard, system-aa, system-queue, system-tod, unknown), plus
their dependent records — per-user answer rules, auto-attendant
discovery metadata, callqueue/park config, and queue agents.

Five new tables, all pure-additive:

  - preflight_user
      Master inventory. classify_variant CHECK constraint enforces the
      5 known dispatch values per banked discipline (CHECK over ENUM
      preserves migration symmetry; extend per-discovery in future
      sub-phases). is_destination_writable is the Phase 3 hint column;
      Phase 3 skips writes for variants flagged false.

  - preflight_user_answer_rule
      Per-user routing rules. 6 structured top-level columns +
      heterogeneous 7-sub-object payload preserved in raw_response.
      FK CASCADE to preflight_user (parent-child within entity
      hierarchy precedent from 2-ii.5).

  - preflight_auto_attendant
      Discovery shape only (5 fields). The recursive menu-tree at
      read_path is DEFERRED to 2-iii.5; read_path captured verbatim
      so the follow-up can fetch without re-running discovery.

  - preflight_call_queue
      Unified queue + park. callqueue_dispatch_type is structural
      metadata (not a Pydantic Discriminator); Phase 3 dispatches
      queue-vs-park write paths on this column.
      recording_configuration is compliance-load-bearing, sourced
      from detail endpoint via N+1 fetch.

  - preflight_call_queue_agent
      One row per agent record (SIP URI primary identity). Bulk
      /agents endpoint capture per banked discipline.

No FK between captured business entities — soft alignment only, per
Section 5 Q4 decision (FKs would conflict with capture-verbatim
ordering; alignment-warning system surfaces drift instead).
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "013_preflight_user_capture"
down_revision: str | None = "012_preflight_timeframe_shapes"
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
    # ---- preflight_user --------------------------------------------------
    op.create_table(
        "preflight_user",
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
        # Variant tag + Phase 3 hint
        sa.Column("classify_variant", sa.String(), nullable=False),
        sa.Column("is_destination_writable", sa.Boolean(), nullable=False),
        # Identity
        sa.Column("source_domain", sa.String(), nullable=False),
        sa.Column("source_user_ext", sa.String(), nullable=False),
        sa.Column("login_username", sa.String(), nullable=False),
        sa.Column("service_code", sa.String(), nullable=True),
        # Name + scope
        sa.Column("name_first_name", sa.String(), nullable=True),
        sa.Column("name_last_name", sa.String(), nullable=True),
        sa.Column("user_scope", sa.String(), nullable=True),
        sa.Column("department", sa.String(), nullable=True),
        sa.Column("site", sa.String(), nullable=True),
        sa.Column("language_token", sa.String(), nullable=True),
        # Locale
        sa.Column("time_zone", sa.String(), nullable=True),
        sa.Column("area_code", sa.Integer(), nullable=True),
        # Dial
        sa.Column("dial_plan", sa.String(), nullable=True),
        sa.Column("dial_policy", sa.String(), nullable=True),
        # Caller ID (polymorphic str|int per banked discipline — TEXT)
        sa.Column("caller_id_name", sa.String(), nullable=True),
        sa.Column("caller_id_number", sa.String(), nullable=True),
        sa.Column("caller_id_number_emergency", sa.String(), nullable=True),
        sa.Column("emergency_address_id", sa.String(), nullable=True),
        sa.Column("emergency_address_source", sa.String(), nullable=True),
        # Compliance (load-bearing)
        sa.Column("recording_configuration", sa.String(), nullable=True),
        sa.Column("call_recordings_hide_from_others_enabled", sa.String(), nullable=True),
        # Account
        sa.Column("email", sa.String(), nullable=True),
        sa.Column("voicemail_login_pin", sa.String(), nullable=True),
        sa.Column(
            "mfa",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        # Voicemail config
        sa.Column("vmail_type", sa.String(), nullable=True),
        sa.Column("voicemail_enabled", sa.String(), nullable=True),
        sa.Column("voicemail_transcription_enabled", sa.String(), nullable=True),
        sa.Column("voicemail_greeting_index", sa.String(), nullable=True),
        sa.Column("voicemail_playback_announce_caller_id", sa.String(), nullable=True),
        sa.Column("voicemail_playback_announce_date_time_received", sa.String(), nullable=True),
        sa.Column("voicemail_playback_sort_newest_to_oldest", sa.String(), nullable=True),
        sa.Column(
            "email_send_alert_data_storage_limit_reached_enabled",
            sa.String(),
            nullable=True,
        ),
        sa.Column("email_send_alert_new_missed_call_enabled", sa.String(), nullable=True),
        sa.Column("email_send_alert_new_voicemail_enabled", sa.String(), nullable=True),
        sa.Column("email_send_alert_new_voicemail_behavior", sa.String(), nullable=True),
        sa.Column("email_send_alert_new_voicemail_cc_list_csv", sa.String(), nullable=True),
        sa.Column("limits_max_data_storage_kilobytes", sa.Integer(), nullable=True),
        # Audit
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
        sa.CheckConstraint(
            "classify_variant IN ('standard', 'auto_attendant', "
            "'queue_or_park', 'time_of_day', 'unknown')",
            name="preflight_user_classify_variant_check",
        ),
        sa.UniqueConstraint(
            "preflight_run_id",
            "source_user_ext",
            name="uq_preflight_user_run_ext",
        ),
    )
    op.create_index("ix_preflight_user_tenant", "preflight_user", ["tenant_id"])
    op.create_index("ix_preflight_user_run", "preflight_user", ["preflight_run_id"])
    op.create_index("ix_preflight_user_domain", "preflight_user", ["preflight_domain_id"])
    op.create_index(
        "ix_preflight_user_classify_variant", "preflight_user", ["classify_variant"]
    )
    op.create_index(
        "ix_preflight_user_login_username", "preflight_user", ["login_username"]
    )
    _attach_updated_at_trigger("preflight_user")

    # ---- preflight_user_answer_rule -------------------------------------
    op.create_table(
        "preflight_user_answer_rule",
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
            "preflight_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("preflight_user.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source_domain", sa.String(), nullable=False),
        sa.Column("source_user_ext", sa.String(), nullable=False),
        sa.Column("source_time_frame_name", sa.String(), nullable=False),
        sa.Column("ordinal_priority", sa.Integer(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("enabled", sa.String(), nullable=True),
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
            "preflight_user_id",
            "ordinal_priority",
            name="uq_preflight_user_answer_rule_run_user_ordinal",
        ),
    )
    op.create_index(
        "ix_preflight_user_answer_rule_tenant",
        "preflight_user_answer_rule",
        ["tenant_id"],
    )
    op.create_index(
        "ix_preflight_user_answer_rule_run",
        "preflight_user_answer_rule",
        ["preflight_run_id"],
    )
    op.create_index(
        "ix_preflight_user_answer_rule_user",
        "preflight_user_answer_rule",
        ["preflight_user_id"],
    )
    _attach_updated_at_trigger("preflight_user_answer_rule")

    # ---- preflight_auto_attendant ---------------------------------------
    op.create_table(
        "preflight_auto_attendant",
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
        sa.Column("attendant_name", sa.String(), nullable=False),
        sa.Column("source_user_ext", sa.String(), nullable=False),
        sa.Column("starting_prompt", sa.String(), nullable=True),
        sa.Column("read_path", sa.String(), nullable=True),
        sa.Column(
            "timeframes",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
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
            "source_user_ext",
            name="uq_preflight_auto_attendant_run_user",
        ),
    )
    op.create_index(
        "ix_preflight_auto_attendant_tenant", "preflight_auto_attendant", ["tenant_id"]
    )
    op.create_index(
        "ix_preflight_auto_attendant_run",
        "preflight_auto_attendant",
        ["preflight_run_id"],
    )
    op.create_index(
        "ix_preflight_auto_attendant_domain",
        "preflight_auto_attendant",
        ["preflight_domain_id"],
    )
    _attach_updated_at_trigger("preflight_auto_attendant")

    # ---- preflight_call_queue -------------------------------------------
    op.create_table(
        "preflight_call_queue",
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
        # Identity + structural-metadata discriminator
        sa.Column("source_domain", sa.String(), nullable=False),
        sa.Column("source_callqueue_ext", sa.String(), nullable=False),
        sa.Column("description", sa.String(), nullable=True),
        sa.Column("callqueue_dispatch_type", sa.String(), nullable=True),
        # Common (queue + park)
        sa.Column("callqueue_calculate_statistics", sa.String(), nullable=True),
        sa.Column("callqueue_agent_auto_logout_after_missed", sa.String(), nullable=True),
        sa.Column("callqueue_agent_dispatch_timeout_seconds", sa.Integer(), nullable=True),
        sa.Column("callqueue_debug", sa.String(), nullable=True),
        sa.Column("callqueue_force_full_intro_playback", sa.String(), nullable=True),
        sa.Column("callqueue_max_callback_queueing_hours", sa.Integer(), nullable=True),
        sa.Column(
            "callqueue_max_current_callers_to_accept_new_callers",
            sa.Integer(),
            nullable=True,
        ),
        sa.Column(
            "callqueue_max_current_wait_to_accept_new_callers_seconds",
            sa.Integer(),
            nullable=True,
        ),
        sa.Column("callqueue_max_wait_timeout_minutes", sa.Integer(), nullable=True),
        sa.Column(
            "callqueue_require_available_agents_to_accept_new_callers",
            sa.String(),
            nullable=True,
        ),
        sa.Column("callqueue_sms_enable", sa.String(), nullable=True),
        sa.Column("site", sa.String(), nullable=True),
        sa.Column("subscriber_group", sa.String(), nullable=True),
        # Compliance (detail endpoint)
        sa.Column("recording_configuration", sa.String(), nullable=True),
        # Queue-only
        sa.Column("callqueue_count_agents_total", sa.Integer(), nullable=True),
        sa.Column("callqueue_sim_ring_1st_round", sa.Integer(), nullable=True),
        sa.Column("callqueue_sim_ring_increment", sa.Integer(), nullable=True),
        # List-only runtime aggregates
        sa.Column("agent_loggedin_count", sa.Integer(), nullable=True),
        sa.Column("callqueue_count_agents_available", sa.Integer(), nullable=True),
        sa.Column("active_queued_calls_total_current", sa.Integer(), nullable=True),
        # Unknown-shape field — captured as JSONB
        sa.Column("callqueue_source_match", postgresql.JSONB(), nullable=True),
        # Audit (both endpoints' raw bags)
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
            "source_callqueue_ext",
            name="uq_preflight_call_queue_run_ext",
        ),
    )
    op.create_index(
        "ix_preflight_call_queue_tenant", "preflight_call_queue", ["tenant_id"]
    )
    op.create_index(
        "ix_preflight_call_queue_run", "preflight_call_queue", ["preflight_run_id"]
    )
    op.create_index(
        "ix_preflight_call_queue_domain",
        "preflight_call_queue",
        ["preflight_domain_id"],
    )
    op.create_index(
        "ix_preflight_call_queue_dispatch_type",
        "preflight_call_queue",
        ["callqueue_dispatch_type"],
    )
    _attach_updated_at_trigger("preflight_call_queue")

    # ---- preflight_call_queue_agent --------------------------------------
    op.create_table(
        "preflight_call_queue_agent",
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
        # Identity + soft refs (no FK to preflight_user / preflight_call_queue)
        sa.Column("source_domain", sa.String(), nullable=False),
        sa.Column("source_callqueue_ext", sa.String(), nullable=False),
        sa.Column("callqueue_agent_id", sa.String(), nullable=False),
        sa.Column("login_username", sa.String(), nullable=False),
        # Identity fields
        sa.Column("name_first_name", sa.String(), nullable=True),
        sa.Column("name_last_name", sa.String(), nullable=True),
        sa.Column("name_full_name", sa.String(), nullable=True),
        sa.Column("ordinal_order", sa.Integer(), nullable=True),
        # Agent config
        sa.Column("callqueue_agent_availability_type", sa.String(), nullable=True),
        sa.Column("callqueue_agent_availability_for_dispatch", sa.String(), nullable=True),
        sa.Column("callqueue_agent_wrap_up_allowance_seconds", sa.Integer(), nullable=True),
        sa.Column("callqueue_agent_has_registered_devices", sa.String(), nullable=True),
        sa.Column(
            "callqueue_agent_dispatch_queue_priority_ordinal",
            sa.Integer(),
            nullable=True,
        ),
        sa.Column("auto_ans", sa.String(), nullable=True),
        # Bulk-endpoint-only
        sa.Column("queue_list", sa.Integer(), nullable=True),
        sa.Column("queue_list_status", sa.String(), nullable=True),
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
            "callqueue_agent_id",
            name="uq_preflight_call_queue_agent_run_sip",
        ),
    )
    op.create_index(
        "ix_preflight_call_queue_agent_tenant",
        "preflight_call_queue_agent",
        ["tenant_id"],
    )
    op.create_index(
        "ix_preflight_call_queue_agent_run",
        "preflight_call_queue_agent",
        ["preflight_run_id"],
    )
    op.create_index(
        "ix_preflight_call_queue_agent_callqueue_ext",
        "preflight_call_queue_agent",
        ["source_callqueue_ext"],
    )
    op.create_index(
        "ix_preflight_call_queue_agent_login_username",
        "preflight_call_queue_agent",
        ["login_username"],
    )
    _attach_updated_at_trigger("preflight_call_queue_agent")


def downgrade() -> None:
    # Drop in reverse FK-dependency order.
    _drop_updated_at_trigger("preflight_call_queue_agent")
    op.drop_index(
        "ix_preflight_call_queue_agent_login_username",
        table_name="preflight_call_queue_agent",
    )
    op.drop_index(
        "ix_preflight_call_queue_agent_callqueue_ext",
        table_name="preflight_call_queue_agent",
    )
    op.drop_index(
        "ix_preflight_call_queue_agent_run", table_name="preflight_call_queue_agent"
    )
    op.drop_index(
        "ix_preflight_call_queue_agent_tenant",
        table_name="preflight_call_queue_agent",
    )
    op.drop_table("preflight_call_queue_agent")

    _drop_updated_at_trigger("preflight_call_queue")
    op.drop_index(
        "ix_preflight_call_queue_dispatch_type", table_name="preflight_call_queue"
    )
    op.drop_index("ix_preflight_call_queue_domain", table_name="preflight_call_queue")
    op.drop_index("ix_preflight_call_queue_run", table_name="preflight_call_queue")
    op.drop_index("ix_preflight_call_queue_tenant", table_name="preflight_call_queue")
    op.drop_table("preflight_call_queue")

    _drop_updated_at_trigger("preflight_auto_attendant")
    op.drop_index(
        "ix_preflight_auto_attendant_domain", table_name="preflight_auto_attendant"
    )
    op.drop_index(
        "ix_preflight_auto_attendant_run", table_name="preflight_auto_attendant"
    )
    op.drop_index(
        "ix_preflight_auto_attendant_tenant", table_name="preflight_auto_attendant"
    )
    op.drop_table("preflight_auto_attendant")

    _drop_updated_at_trigger("preflight_user_answer_rule")
    op.drop_index(
        "ix_preflight_user_answer_rule_user", table_name="preflight_user_answer_rule"
    )
    op.drop_index(
        "ix_preflight_user_answer_rule_run", table_name="preflight_user_answer_rule"
    )
    op.drop_index(
        "ix_preflight_user_answer_rule_tenant", table_name="preflight_user_answer_rule"
    )
    op.drop_table("preflight_user_answer_rule")

    _drop_updated_at_trigger("preflight_user")
    op.drop_index("ix_preflight_user_login_username", table_name="preflight_user")
    op.drop_index("ix_preflight_user_classify_variant", table_name="preflight_user")
    op.drop_index("ix_preflight_user_domain", table_name="preflight_user")
    op.drop_index("ix_preflight_user_run", table_name="preflight_user")
    op.drop_index("ix_preflight_user_tenant", table_name="preflight_user")
    op.drop_table("preflight_user")
