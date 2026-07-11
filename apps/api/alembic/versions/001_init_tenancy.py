"""init tenancy: tenants, users, invitations + role enums + updated_at trigger

Revision ID: 001_init_tenancy
Revises:
Create Date: 2026-05-10

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "001_init_tenancy"
down_revision: str | None = None
branch_labels: str | None = None
depends_on: str | None = None


SET_UPDATED_AT_FN = """
CREATE OR REPLACE FUNCTION trigger_set_updated_at()
RETURNS trigger AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""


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

    tenant_status = postgresql.ENUM(
        "active", "suspended", "archived", name="tenant_status", create_type=False
    )
    user_role = postgresql.ENUM(
        "uponai_admin", "tenant_user", name="user_role", create_type=False
    )
    invitation_status = postgresql.ENUM(
        "pending",
        "accepted",
        "expired",
        "revoked",
        name="invitation_status",
        create_type=False,
    )
    tenant_status.create(bind, checkfirst=False)
    user_role.create(bind, checkfirst=False)
    invitation_status.create(bind, checkfirst=False)

    op.execute(SET_UPDATED_AT_FN)

    op.create_table(
        "tenants",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("slug", sa.String(), nullable=False),
        sa.Column(
            "status",
            tenant_status,
            nullable=False,
            server_default=sa.text("'active'"),
        ),
        sa.Column(
            "plan",
            sa.String(),
            nullable=False,
            server_default=sa.text("'standard'"),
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
        sa.UniqueConstraint("slug", name="uq_tenants_slug"),
    )
    op.create_index("ix_tenants_status", "tenants", ["status"])
    _attach_updated_at_trigger("tenants")

    op.create_table(
        "users",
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
        sa.Column("external_id", sa.String(), nullable=False),
        sa.Column("email", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("role", user_role, nullable=False),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.UniqueConstraint("external_id", name="uq_users_external_id"),
        sa.CheckConstraint(
            "(role = 'uponai_admin' AND tenant_id IS NULL) "
            "OR (role = 'tenant_user' AND tenant_id IS NOT NULL)",
            name="ck_users_role_tenant_consistency",
        ),
    )
    op.create_index("ix_users_tenant_id", "users", ["tenant_id"])
    # Functional unique index on lower(email) — case-insensitive.
    op.execute(
        "CREATE UNIQUE INDEX ux_users_email_lower ON users (lower(email));"
    )
    _attach_updated_at_trigger("users")

    op.create_table(
        "invitations",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("email", sa.String(), nullable=False),
        sa.Column("tenant_name", sa.String(), nullable=False),
        sa.Column(
            "inviter_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("token_hash", sa.String(), nullable=False),
        sa.Column(
            "status",
            invitation_status,
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column(
            "expires_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now() + interval '7 days'"),
        ),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "accepted_by_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=True,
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
        sa.UniqueConstraint("token_hash", name="uq_invitations_token_hash"),
    )
    op.create_index("ix_invitations_email", "invitations", ["email"])
    op.create_index("ix_invitations_status", "invitations", ["status"])
    op.create_index("ix_invitations_expires_at", "invitations", ["expires_at"])
    _attach_updated_at_trigger("invitations")


def downgrade() -> None:
    bind = op.get_bind()

    _drop_updated_at_trigger("invitations")
    op.drop_index("ix_invitations_expires_at", table_name="invitations")
    op.drop_index("ix_invitations_status", table_name="invitations")
    op.drop_index("ix_invitations_email", table_name="invitations")
    op.drop_table("invitations")

    _drop_updated_at_trigger("users")
    op.execute("DROP INDEX IF EXISTS ux_users_email_lower;")
    op.drop_index("ix_users_tenant_id", table_name="users")
    op.drop_table("users")

    _drop_updated_at_trigger("tenants")
    op.drop_index("ix_tenants_status", table_name="tenants")
    op.drop_table("tenants")

    op.execute("DROP FUNCTION IF EXISTS trigger_set_updated_at();")

    postgresql.ENUM(name="invitation_status").drop(bind, checkfirst=False)
    postgresql.ENUM(name="user_role").drop(bind, checkfirst=False)
    postgresql.ENUM(name="tenant_status").drop(bind, checkfirst=False)
