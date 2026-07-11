"""bump alembic_version column to VARCHAR(64)

Revision ID: 009_alembic_version_64_chars
Revises: 008_fix_domain_constraint_name
Create Date: 2026-05-13

The default alembic_version.version_num is VARCHAR(32). Migration 008 hit
this with its original 39-char name and had to rename to fit. The spec's
planned Phase 2 migrations (e.g., 004_preflight_dryrun_checkpoints,
34 chars) will hit this again.

Bumping to VARCHAR(64) gives runway through every plausible migration name
without character-counting. The practical limit of 32 chars is still
enforced at commit time via apps/api/scripts/check_revision_ids.py — the
bumped column is the safety net, not the target.

Downgrade caveat: if any revision_id between 33-64 chars exists in the
alembic_version row at downgrade time (only possible if the pre-commit
hook is bypassed), ALTER COLUMN ... TYPE VARCHAR(32) will fail. Rename
the offending revision before downgrading 009.
"""

from __future__ import annotations

from alembic import op

revision: str = "009_alembic_version_64_chars"
down_revision: str | None = "008_fix_domain_constraint_name"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE alembic_version ALTER COLUMN version_num TYPE VARCHAR(64)")


def downgrade() -> None:
    op.execute("ALTER TABLE alembic_version ALTER COLUMN version_num TYPE VARCHAR(32)")
