"""fix mangled check constraint name on domain_mappings

Revision ID: 008_fix_domain_constraint_name
Revises: 007_tenant_default_user_password
Create Date: 2026-05-13

Migration 002 passed an already-ck_-prefixed name to sa.CheckConstraint,
which the SQLAlchemy naming convention (app/db/base.py) then
double-prefixed and Postgres truncated + hashed:

  declared:  ck_domain_mappings_postscript_override_requires_destination
  stored:    ck_domain_mappings_ck_domain_mappings_postscript_overri_a09d

The constraint enforces correctly but its stored name does not match
what app/models/domain_mapping.py declares. This blocks any future
migration that references the constraint by name (op.drop_constraint,
ALTER CONSTRAINT ... RENAME TO, etc.). Phase 1.5 will be the first
phase to CRUD against domain_mappings; resolving this before then.

The mangled name is deterministic: SQLAlchemy's identifier truncation
hashes the full pre-truncated name with a stable algorithm, so every
database created from the existing 001-007 chain under the project's
sqlalchemy==2.0.49 pin has the same stored name. Hard-coding it here
is safe.

Reversible: downgrade restores the mangled name so the chain is
symmetric. Migration 002 is NOT edited — it remains historically
accurate; the fix lands forward via this revision.

Tracked under PROJECT_ROADMAP.md "Known Issues / Tech Debt" from
commit ea94cfd.
"""

from __future__ import annotations

from alembic import op

revision: str = "008_fix_domain_constraint_name"
down_revision: str | None = "007_tenant_default_user_password"
branch_labels: str | None = None
depends_on: str | None = None

_MANGLED = "ck_domain_mappings_ck_domain_mappings_postscript_overri_a09d"
_CLEAN = "ck_domain_mappings_postscript_override_requires_destination"


def upgrade() -> None:
    op.execute(
        f'ALTER TABLE domain_mappings RENAME CONSTRAINT "{_MANGLED}" TO "{_CLEAN}"'
    )


def downgrade() -> None:
    op.execute(
        f'ALTER TABLE domain_mappings RENAME CONSTRAINT "{_CLEAN}" TO "{_MANGLED}"'
    )
