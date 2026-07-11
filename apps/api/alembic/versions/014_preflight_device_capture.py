"""preflight device capture (2-iv)

Revision ID: 014_preflight_device_capture
Revises: 013_preflight_user_capture
Create Date: 2026-05-17

Phase 2-iv: Device capture across both NetSapiens endpoint surfaces —
the domain-scoped /phones master inventory and the per-user
/users/{ext}/devices list. Two new tables, pure-additive.

  - preflight_phone
      Master inventory from /domains/{d}/phones. 24 SIP URI slots
      enumerated explicitly (no loop / no array column) per Section
      4 C1. Decorated keys like
      `device-provisioning-sip-uri-1-shared-line-enabled;private==no;shared==yes`
      land in raw_response via Pydantic extra="allow" (Discipline 17).

      One encrypted secret field (device_provisioning_password) using
      the per-row shared-DEK envelope (Discipline 13). Discipline 18
      invariant (encrypted_dek non-NULL iff any *_present=true) is
      enforced at the service layer in encrypt_row_fields, not by DB
      CHECK in this phase.

      MAC is nullable to accommodate future /phones rows with null MAC
      (Algo door phones, edge-case provisioning records — Section 1
      final lock). All probe-observed records have populated MACs; the
      nullable column protects against future shape variation without
      breaking schema invariants. Partial unique index on
      (preflight_run_id, preflight_domain_id, device_provisioning_mac_address)
      WHERE device_provisioning_mac_address IS NOT NULL enforces
      per-domain-per-run uniqueness when MAC is populated.

  - preflight_user_device
      Per-user endpoint records from /domains/{d}/users/{ext}/devices.
      classify_endpoint_type carries the Phase 3 dispatch decision
      (7-variant CHECK below). is_destination_writable is the Phase 3
      hint per the Phase 2-iii precedent.

      Two encrypted secret fields (device_provisioning_password and
      device_sip_registration_password) share one encrypted_dek per
      row per Discipline 13. Discipline 18 invariant enforced at the
      service layer.

      FK CASCADE to preflight_user (parent-child precedent from
      2-ii.5 / 2-iii). Uniqueness on (run, user, device).

Both tables follow the captured-business-entity rule from Section 5
Q4: no FK between preflight_phone and preflight_user_device — soft
alignment only. The alignment-warning system (Section 3 §3.5)
surfaces drift.

Discipline 19: this migration's _ENDPOINT_TYPES tuple is a frozen
snapshot of app/models/_endpoint_types.py AS OF THE FILE'S CREATION
DATE (2026-05-17). It is NOT imported from the live constants
module. When the taxonomy evolves, add a new migration; do not edit
this one.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "014_preflight_device_capture"
down_revision: str | None = "013_preflight_user_capture"
branch_labels: str | None = None
depends_on: str | None = None

# Discipline 19: frozen snapshot of app/models/_endpoint_types.py
# ENDPOINT_TYPES tuple AS OF 2026-05-17. Migrations are historical
# artifacts; if the live module changes, write a new migration —
# do not mutate this tuple.
_ENDPOINT_TYPES: tuple[str, ...] = (
    "physical_phone_active",
    "physical_phone_inactive",
    "physical_phone_ghost",
    "acrobits_softphone",
    "netsapiens_mobile_ios",
    "netsapiens_mobile_android",
    "unknown_endpoint",
)

_ENDPOINT_TYPES_CHECK_EXPR: str = (
    "classify_endpoint_type IN (" + ", ".join(f"'{v}'" for v in _ENDPOINT_TYPES) + ")"
)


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
    # ---- preflight_phone -------------------------------------------------
    op.create_table(
        "preflight_phone",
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
        # Identity
        sa.Column("source_domain", sa.String(), nullable=False),
        sa.Column("device_provisioning_mac_address", sa.String(), nullable=True),
        # Provisioning
        sa.Column("device_provisioning_username", sa.String(), nullable=True),
        sa.Column(
            "device_provisioning_registration_core_server",
            sa.String(),
            nullable=True,
        ),
        sa.Column("device_provisioning_sip_transport_protocol", sa.String(), nullable=True),
        sa.Column("device_models_brand_and_model", sa.String(), nullable=True),
        # SIP URI slots — 24 enumerated explicitly (C1). The shared-line
        # decorated keys live in raw_response only (Discipline 17).
        sa.Column("device_provisioning_sip_uri_1", sa.String(), nullable=True),
        sa.Column("device_provisioning_sip_uri_2", sa.String(), nullable=True),
        sa.Column("device_provisioning_sip_uri_3", sa.String(), nullable=True),
        sa.Column("device_provisioning_sip_uri_4", sa.String(), nullable=True),
        sa.Column("device_provisioning_sip_uri_5", sa.String(), nullable=True),
        sa.Column("device_provisioning_sip_uri_6", sa.String(), nullable=True),
        sa.Column("device_provisioning_sip_uri_7", sa.String(), nullable=True),
        sa.Column("device_provisioning_sip_uri_8", sa.String(), nullable=True),
        sa.Column("device_provisioning_sip_uri_9", sa.String(), nullable=True),
        sa.Column("device_provisioning_sip_uri_10", sa.String(), nullable=True),
        sa.Column("device_provisioning_sip_uri_11", sa.String(), nullable=True),
        sa.Column("device_provisioning_sip_uri_12", sa.String(), nullable=True),
        sa.Column("device_provisioning_sip_uri_13", sa.String(), nullable=True),
        sa.Column("device_provisioning_sip_uri_14", sa.String(), nullable=True),
        sa.Column("device_provisioning_sip_uri_15", sa.String(), nullable=True),
        sa.Column("device_provisioning_sip_uri_16", sa.String(), nullable=True),
        sa.Column("device_provisioning_sip_uri_17", sa.String(), nullable=True),
        sa.Column("device_provisioning_sip_uri_18", sa.String(), nullable=True),
        sa.Column("device_provisioning_sip_uri_19", sa.String(), nullable=True),
        sa.Column("device_provisioning_sip_uri_20", sa.String(), nullable=True),
        sa.Column("device_provisioning_sip_uri_21", sa.String(), nullable=True),
        sa.Column("device_provisioning_sip_uri_22", sa.String(), nullable=True),
        sa.Column("device_provisioning_sip_uri_23", sa.String(), nullable=True),
        sa.Column("device_provisioning_sip_uri_24", sa.String(), nullable=True),
        # Secondary fields (TEXT NULL)
        sa.Column("device_models_overrides_blob", sa.String(), nullable=True),
        sa.Column("device_sip_registration_state", sa.String(), nullable=True),
        sa.Column(
            "device_sip_registration_expires_datetime",
            sa.String(),
            nullable=True,
        ),
        sa.Column(
            "device_provisioning_last_retrieved_datetime",
            sa.String(),
            nullable=True,
        ),
        sa.Column("dir_inc", sa.String(), nullable=True),
        sa.Column("notes", sa.String(), nullable=True),
        sa.Column("global_one_time_pass", sa.String(), nullable=True),
        sa.Column("reseller", sa.String(), nullable=True),
        # Encryption envelope (1 secret field; encrypted_dek shared even
        # with a single field for service-layer uniformity with
        # preflight_user_device). Discipline 18 enforced at service.
        sa.Column("encrypted_dek", sa.LargeBinary(), nullable=True),
        sa.Column(
            "device_provisioning_password_encrypted",
            sa.LargeBinary(),
            nullable=True,
        ),
        sa.Column("device_provisioning_password_iv", sa.LargeBinary(), nullable=True),
        sa.Column(
            "device_provisioning_password_auth_tag",
            sa.LargeBinary(),
            nullable=True,
        ),
        sa.Column(
            "device_provisioning_password_present",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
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
    )
    op.create_index("ix_preflight_phone_tenant", "preflight_phone", ["tenant_id"])
    op.create_index("ix_preflight_phone_run", "preflight_phone", ["preflight_run_id"])
    op.create_index("ix_preflight_phone_domain", "preflight_phone", ["preflight_domain_id"])
    op.create_index(
        "ix_preflight_phone_mac", "preflight_phone", ["device_provisioning_mac_address"]
    )
    # Partial unique per Section 1 final lock: per-domain-per-run
    # uniqueness when MAC is populated. NULL MACs (Algo door phones,
    # edge-case provisioning records) are allowed to coexist.
    op.create_index(
        "uq_preflight_phone_run_domain_mac",
        "preflight_phone",
        ["preflight_run_id", "preflight_domain_id", "device_provisioning_mac_address"],
        unique=True,
        postgresql_where=sa.text("device_provisioning_mac_address IS NOT NULL"),
    )
    _attach_updated_at_trigger("preflight_phone")

    # ---- preflight_user_device ------------------------------------------
    op.create_table(
        "preflight_user_device",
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
            "preflight_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("preflight_user.id", ondelete="CASCADE"),
            nullable=False,
        ),
        # Identity
        sa.Column("source_domain", sa.String(), nullable=False),
        sa.Column("source_user_ext", sa.String(), nullable=False),
        sa.Column("device", sa.String(), nullable=False),
        sa.Column("login_username", sa.String(), nullable=True),
        sa.Column("name_full_name", sa.String(), nullable=True),
        # Classification + Phase 3 hint
        sa.Column("classify_endpoint_type", sa.String(), nullable=False),
        sa.Column("is_destination_writable", sa.Boolean(), nullable=False),
        # Primary device fields (TEXT NULL)
        sa.Column("device_provisioning_mac_address", sa.String(), nullable=True),
        sa.Column("device_sip_registration_user_agent", sa.String(), nullable=True),
        sa.Column("device_sip_registration_state", sa.String(), nullable=True),
        sa.Column("device_sip_registration_uri", sa.String(), nullable=True),
        sa.Column("emergency_address_id", sa.String(), nullable=True),
        sa.Column("caller_id_number_emergency", sa.String(), nullable=True),
        # Integer
        sa.Column("device_provisioning_line", sa.Integer(), nullable=True),
        # Secondary device fields (TEXT NULL)
        sa.Column("device_provisioning_username", sa.String(), nullable=True),
        sa.Column(
            "device_provisioning_registration_core_server",
            sa.String(),
            nullable=True,
        ),
        sa.Column("device_provisioning_sip_transport_protocol", sa.String(), nullable=True),
        sa.Column("device_provisioning_overrides", sa.String(), nullable=True),
        sa.Column("device_models_model", sa.String(), nullable=True),
        sa.Column("device_level_call_recording_enabled", sa.String(), nullable=True),
        sa.Column("device_srtp_enabled", sa.String(), nullable=True),
        sa.Column("device_push_enabled", sa.String(), nullable=True),
        sa.Column("device_force_notify_new_voicemails_enabled", sa.String(), nullable=True),
        sa.Column("auto_answer_enabled", sa.String(), nullable=True),
        sa.Column("core_server", sa.String(), nullable=True),
        sa.Column("emergency_address_source_ip_address", sa.String(), nullable=True),
        # Encryption envelope — 2 secret fields share one row-DEK per
        # Discipline 13. Discipline 18 invariant enforced at service.
        sa.Column("encrypted_dek", sa.LargeBinary(), nullable=True),
        sa.Column(
            "device_provisioning_password_encrypted",
            sa.LargeBinary(),
            nullable=True,
        ),
        sa.Column("device_provisioning_password_iv", sa.LargeBinary(), nullable=True),
        sa.Column(
            "device_provisioning_password_auth_tag",
            sa.LargeBinary(),
            nullable=True,
        ),
        sa.Column(
            "device_provisioning_password_present",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column(
            "device_sip_registration_password_encrypted",
            sa.LargeBinary(),
            nullable=True,
        ),
        sa.Column("device_sip_registration_password_iv", sa.LargeBinary(), nullable=True),
        sa.Column(
            "device_sip_registration_password_auth_tag",
            sa.LargeBinary(),
            nullable=True,
        ),
        sa.Column(
            "device_sip_registration_password_present",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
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
            _ENDPOINT_TYPES_CHECK_EXPR,
            name="preflight_user_device_classify_endpoint_type_check",
        ),
        sa.UniqueConstraint(
            "preflight_run_id",
            "preflight_user_id",
            "device",
            name="uq_preflight_user_device_run_user_device",
        ),
    )
    op.create_index("ix_preflight_user_device_tenant", "preflight_user_device", ["tenant_id"])
    op.create_index(
        "ix_preflight_user_device_run",
        "preflight_user_device",
        ["preflight_run_id"],
    )
    op.create_index(
        "ix_preflight_user_device_domain",
        "preflight_user_device",
        ["preflight_domain_id"],
    )
    op.create_index(
        "ix_preflight_user_device_user",
        "preflight_user_device",
        ["preflight_user_id"],
    )
    op.create_index(
        "ix_preflight_user_device_mac",
        "preflight_user_device",
        ["device_provisioning_mac_address"],
    )
    op.create_index(
        "ix_preflight_user_device_classify_endpoint_type",
        "preflight_user_device",
        ["classify_endpoint_type"],
    )
    _attach_updated_at_trigger("preflight_user_device")


def downgrade() -> None:
    # Drop in reverse order. Risk #9 mitigation: explicitly drop the CHECK
    # constraint before drop_table to prevent any pg_catalog orphan-name
    # edge case. drop_table cascades to indexes, FKs, and unique constraint.

    _drop_updated_at_trigger("preflight_user_device")
    op.drop_index(
        "ix_preflight_user_device_classify_endpoint_type",
        table_name="preflight_user_device",
    )
    op.drop_index("ix_preflight_user_device_mac", table_name="preflight_user_device")
    op.drop_index("ix_preflight_user_device_user", table_name="preflight_user_device")
    op.drop_index("ix_preflight_user_device_domain", table_name="preflight_user_device")
    op.drop_index("ix_preflight_user_device_run", table_name="preflight_user_device")
    op.drop_index("ix_preflight_user_device_tenant", table_name="preflight_user_device")
    op.drop_constraint(
        "preflight_user_device_classify_endpoint_type_check",
        "preflight_user_device",
        type_="check",
    )
    op.drop_table("preflight_user_device")

    _drop_updated_at_trigger("preflight_phone")
    op.drop_index("uq_preflight_phone_run_domain_mac", table_name="preflight_phone")
    op.drop_index("ix_preflight_phone_mac", table_name="preflight_phone")
    op.drop_index("ix_preflight_phone_domain", table_name="preflight_phone")
    op.drop_index("ix_preflight_phone_run", table_name="preflight_phone")
    op.drop_index("ix_preflight_phone_tenant", table_name="preflight_phone")
    op.drop_table("preflight_phone")
