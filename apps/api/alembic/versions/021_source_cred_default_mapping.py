"""platform_credentials default-mapping fields

Revision ID: 021_source_cred_default_mapping
Revises: 020_platform_cred_core_server
Create Date: 2026-05-24

Adds a default mapping rule to source credentials so an operator can set
ONE rule (postscript strategy, same-domain-name flag, destination
credential, destination postscript) and have it apply to every domain
discovered through the credential — rather than creating 602 individual
domain_mappings rows for a reseller credential. At preflight time, if a
source_domain has no domain_mappings row, the capture-mapping endpoint
synthesizes one from these defaults.

All fields are nullable: a credential without defaults configured (the
old behavior) or a destination credential (where these fields are
meaningless) just leaves them NULL. Validation that override-strategy
requires a destination_postscript is enforced in the service layer, not
at the DB — the existing domain_mappings CheckConstraint catches it at
materialization time.

default_destination_credential_id is a self-referential FK with
ondelete='RESTRICT': deleting a destination credential that some source
credential points at as its default would silently break that source
credential's mapping rule, so we force the operator to clear the
default first.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "021_source_cred_default_mapping"
down_revision: str | None = "020_platform_cred_core_server"
branch_labels: str | None = None
depends_on: str | None = None


# Reference the existing postscript_strategy enum (created in revision 002)
# without re-declaring it — create_type=False prevents Alembic from
# attempting a CREATE TYPE that would fail because the type already exists.
_postscript_strategy = postgresql.ENUM(
    "keep",
    "override",
    name="postscript_strategy",
    create_type=False,
)


def upgrade() -> None:
    op.add_column(
        "platform_credentials",
        sa.Column(
            "default_destination_credential_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("platform_credentials.id", ondelete="RESTRICT"),
            nullable=True,
        ),
    )
    op.add_column(
        "platform_credentials",
        sa.Column("default_same_domain_name", sa.Boolean(), nullable=True),
    )
    op.add_column(
        "platform_credentials",
        sa.Column("default_postscript_strategy", _postscript_strategy, nullable=True),
    )
    op.add_column(
        "platform_credentials",
        sa.Column("default_destination_postscript", sa.String(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("platform_credentials", "default_destination_postscript")
    op.drop_column("platform_credentials", "default_postscript_strategy")
    op.drop_column("platform_credentials", "default_same_domain_name")
    op.drop_column("platform_credentials", "default_destination_credential_id")
