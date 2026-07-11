"""credentials and domain mappings

Revision ID: 002_credentials_and_mappings
Revises: 001_init_tenancy
Create Date: 2026-05-10

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "002_credentials_and_mappings"
down_revision: str | None = "001_init_tenancy"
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

    credential_role = postgresql.ENUM(
        "source", "destination", name="credential_role", create_type=False
    )
    postscript_strategy = postgresql.ENUM(
        "keep", "override", name="postscript_strategy", create_type=False
    )
    credential_role.create(bind, checkfirst=False)
    postscript_strategy.create(bind, checkfirst=False)

    op.create_table(
        "platform_credentials",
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
        sa.Column("label", sa.String(), nullable=False),
        sa.Column("role", credential_role, nullable=False),
        sa.Column("base_url", sa.String(), nullable=False),
        sa.Column("auth_method", sa.String(), nullable=False),
        sa.Column("encrypted_dek", sa.LargeBinary(), nullable=False),
        sa.Column("encrypted_payload", sa.LargeBinary(), nullable=False),
        sa.Column("iv", sa.LargeBinary(), nullable=False),
        sa.Column("auth_tag", sa.LargeBinary(), nullable=False),
        sa.Column("last_validated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_validation_error", sa.String(), nullable=True),
        sa.Column(
            "created_by_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_platform_credentials_tenant_id", "platform_credentials", ["tenant_id"]
    )
    op.create_index(
        "ix_platform_credentials_tenant_role",
        "platform_credentials",
        ["tenant_id", "role"],
    )
    _attach_updated_at_trigger("platform_credentials")

    op.create_table(
        "domain_mappings",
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
        sa.Column("source_domain", sa.String(), nullable=False),
        sa.Column("destination_domain", sa.String(), nullable=False),
        sa.Column("same_domain_name", sa.Boolean(), nullable=False),
        sa.Column("postscript_strategy", postscript_strategy, nullable=False),
        sa.Column("source_postscript", sa.String(), nullable=True),
        sa.Column("destination_postscript", sa.String(), nullable=True),
        sa.Column("notes", sa.String(), nullable=True),
        sa.Column(
            "created_by_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "postscript_strategy <> 'override' OR destination_postscript IS NOT NULL",
            name="ck_domain_mappings_postscript_override_requires_destination",
        ),
    )
    op.create_index("ix_domain_mappings_tenant_id", "domain_mappings", ["tenant_id"])
    # Partial unique index: a soft-deleted mapping doesn't block re-creation.
    op.execute(
        """
        CREATE UNIQUE INDEX ux_domain_mappings_tenant_source
        ON domain_mappings (tenant_id, source_domain)
        WHERE deleted_at IS NULL;
        """
    )
    _attach_updated_at_trigger("domain_mappings")


def downgrade() -> None:
    bind = op.get_bind()

    _drop_updated_at_trigger("domain_mappings")
    op.execute("DROP INDEX IF EXISTS ux_domain_mappings_tenant_source;")
    op.drop_index("ix_domain_mappings_tenant_id", table_name="domain_mappings")
    op.drop_table("domain_mappings")

    _drop_updated_at_trigger("platform_credentials")
    op.drop_index(
        "ix_platform_credentials_tenant_role", table_name="platform_credentials"
    )
    op.drop_index(
        "ix_platform_credentials_tenant_id", table_name="platform_credentials"
    )
    op.drop_table("platform_credentials")

    postgresql.ENUM(name="postscript_strategy").drop(bind, checkfirst=False)
    postgresql.ENUM(name="credential_role").drop(bind, checkfirst=False)
