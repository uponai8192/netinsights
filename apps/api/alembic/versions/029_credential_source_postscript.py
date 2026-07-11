"""platform_credentials.default_source_postscript

Revision ID: 029_src_postscript
Revises: 028_validation_report
Create Date: 2026-06-26

Adds the source-side postscript a credential's default mapping rule
should strip when composing a captured domain's destination_domain.

Pre-fix: capture wrote ``destination_domain = source_domain`` because
``ensure_mapping_from_default`` couldn't compose a real destination
without knowing what to strip (e.g. ``.mv``, ``.50tel``). Operators
manually edited every captured mapping to flip ``same_domain_name=False``
and type the resolved destination — ~602 hand-edits.

Post-fix: per-credential, the operator configures
``default_source_postscript`` once. Capture composes
``destination = source.removesuffix(default_source_postscript) +
default_destination_postscript`` and writes the resolved
``destination_domain``, no hand-edit needed. NULL is fine (means "no
source postscript to strip" — append-only).
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision: str = "029_src_postscript"
down_revision: str | None = "028_validation_report"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column(
        "platform_credentials",
        sa.Column("default_source_postscript", sa.String(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("platform_credentials", "default_source_postscript")
