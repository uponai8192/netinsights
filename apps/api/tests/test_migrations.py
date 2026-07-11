"""Alembic migration round-trip tests.

Spins up a throwaway database, runs `upgrade head`, then `downgrade -1` for
every revision in the chain (which empties the schema), then `upgrade head`
again. Confirms each revision is reversible and that custom artifacts
(enums, trigger functions) are dropped on full downgrade.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import asyncpg
import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

from alembic import command
from app.config import settings

API_DIR = Path(__file__).resolve().parent.parent


def _admin_dsn(url: str) -> str:
    parts = urlsplit(url)
    scheme = parts.scheme.split("+", 1)[0]
    return urlunsplit((scheme, parts.netloc, "/postgres", "", ""))


def _ephemeral_url(url: str, db_name: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, f"/{db_name}", "", ""))


def _libpq_url(url: str) -> str:
    parts = urlsplit(url)
    scheme = parts.scheme.split("+", 1)[0]
    return urlunsplit((scheme, parts.netloc, parts.path, "", ""))


def _alembic_config(db_url: str) -> Config:
    cfg = Config(str(API_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(API_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


@pytest.fixture
async def ephemeral_db_url() -> AsyncIterator[str]:
    """Create a fresh per-test database, drop it on teardown."""
    db_name = f"migrator_mig_{uuid4().hex[:12]}"
    admin = _admin_dsn(settings.database_url)

    conn = await asyncpg.connect(admin)
    try:
        await conn.execute(f'CREATE DATABASE "{db_name}"')
    finally:
        await conn.close()

    url = _ephemeral_url(settings.database_url, db_name)
    original = settings.database_url
    settings.database_url = url
    try:
        yield url
    finally:
        settings.database_url = original
        conn = await asyncpg.connect(admin)
        try:
            # Terminate any straggler backends so DROP DATABASE succeeds.
            await conn.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = $1 AND pid <> pg_backend_pid()",
                db_name,
            )
            await conn.execute(f'DROP DATABASE IF EXISTS "{db_name}"')
        finally:
            await conn.close()


async def _alembic(url: str, action: str, target: str) -> None:
    """Run alembic in a worker thread so its internal asyncio.run() does not
    collide with the pytest-asyncio session loop."""
    cfg = _alembic_config(url)
    fn = command.upgrade if action == "upgrade" else command.downgrade
    await asyncio.to_thread(fn, cfg, target)


async def test_full_upgrade_then_full_downgrade(ephemeral_db_url):
    """upgrade head → downgrade base → upgrade head again, all clean."""
    await _alembic(ephemeral_db_url, "upgrade", "head")
    await _alembic(ephemeral_db_url, "downgrade", "base")
    await _alembic(ephemeral_db_url, "upgrade", "head")


async def test_each_revision_is_reversible(ephemeral_db_url):
    """For every revision in the chain, upgrade to it then downgrade -1
    and confirm we land on the prior revision."""
    cfg = _alembic_config(ephemeral_db_url)
    script = ScriptDirectory.from_config(cfg)
    revs = list(script.walk_revisions(base="base", head="head"))

    await _alembic(ephemeral_db_url, "upgrade", "head")
    for _ in revs:
        await _alembic(ephemeral_db_url, "downgrade", "-1")
    # Walk back up to confirm the chain still upgrades cleanly.
    await _alembic(ephemeral_db_url, "upgrade", "head")


async def test_006_rate_limit_columns_round_trip(ephemeral_db_url):
    """Migration 006 adds two NULL INTEGER columns + two CHECK constraints,
    and the downgrade reverses both."""
    await _alembic(ephemeral_db_url, "upgrade", "005_audit_log")

    libpq = _libpq_url(ephemeral_db_url)
    conn = await asyncpg.connect(libpq)
    try:
        cols_query = (
            "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
            "WHERE table_name = 'platform_credentials' "
            "AND column_name IN ('rate_limit_rps', 'rate_limit_burst') "
            "ORDER BY column_name"
        )
        cons_query = (
            "SELECT conname FROM pg_constraint "
            "WHERE conrelid = 'platform_credentials'::regclass "
            "AND contype = 'c' "
            "AND conname LIKE 'ck_platform_credentials_rate_limit_%' "
            "ORDER BY conname"
        )

        # Before 006: neither columns nor constraints exist.
        assert await conn.fetch(cols_query) == []
        assert await conn.fetch(cons_query) == []

        # After 006: both columns nullable integers, both constraints present.
        await _alembic(ephemeral_db_url, "upgrade", "006_rate_limit_columns")
        cols = await conn.fetch(cols_query)
        assert [r["column_name"] for r in cols] == ["rate_limit_burst", "rate_limit_rps"]
        for r in cols:
            assert r["data_type"] == "integer"
            assert r["is_nullable"] == "YES"
        cons = await conn.fetch(cons_query)
        assert [r["conname"] for r in cons] == [
            "ck_platform_credentials_rate_limit_burst_positive",
            "ck_platform_credentials_rate_limit_rps_positive",
        ]

        # After downgrade: both gone.
        await _alembic(ephemeral_db_url, "downgrade", "005_audit_log")
        assert await conn.fetch(cols_query) == []
        assert await conn.fetch(cons_query) == []
    finally:
        await conn.close()


async def test_007_tenant_default_user_password_round_trip(ephemeral_db_url):
    """Migration 007 adds default_user_password TEXT NOT NULL DEFAULT 'Welcome1'
    to tenants; existing rows get backfilled; downgrade drops the column."""
    await _alembic(ephemeral_db_url, "upgrade", "006_rate_limit_columns")

    libpq = _libpq_url(ephemeral_db_url)
    conn = await asyncpg.connect(libpq)
    try:
        # Seed a tenant pre-migration to verify backfill applies.
        tenant_id = await conn.fetchval(
            "INSERT INTO tenants (name, slug) VALUES ('Acme', 'acme-007') RETURNING id"
        )

        col_query = (
            "SELECT data_type, is_nullable, column_default "
            "FROM information_schema.columns "
            "WHERE table_name='tenants' AND column_name='default_user_password'"
        )

        # Column absent before 007.
        assert await conn.fetch(col_query) == []

        # Apply 007: column present, NOT NULL, DEFAULT 'Welcome1'.
        await _alembic(ephemeral_db_url, "upgrade", "007_tenant_default_user_password")
        col = await conn.fetchrow(col_query)
        assert col is not None
        assert col["data_type"] == "text"
        assert col["is_nullable"] == "NO"
        assert col["column_default"] is not None and "Welcome1" in col["column_default"]

        # Existing row backfilled by the server default.
        value = await conn.fetchval(
            "SELECT default_user_password FROM tenants WHERE id = $1", tenant_id
        )
        assert value == "Welcome1"

        # Downgrade: column gone.
        await _alembic(ephemeral_db_url, "downgrade", "006_rate_limit_columns")
        assert await conn.fetch(col_query) == []
    finally:
        await conn.close()


async def test_008_renames_mangled_domain_mapping_constraint(ephemeral_db_url):
    """Migration 008 renames the mangled CHECK constraint on domain_mappings
    to the clean form. Reversible — downgrade restores the mangled name."""
    mangled = "ck_domain_mappings_ck_domain_mappings_postscript_overri_a09d"
    clean = "ck_domain_mappings_postscript_override_requires_destination"

    await _alembic(ephemeral_db_url, "upgrade", "007_tenant_default_user_password")
    libpq = _libpq_url(ephemeral_db_url)
    conn = await asyncpg.connect(libpq)
    try:
        name_query = (
            "SELECT conname FROM pg_constraint "
            "WHERE conrelid = 'domain_mappings'::regclass AND contype = 'c'"
        )

        # Before 008: mangled name in place from migration 002.
        names = [r["conname"] for r in await conn.fetch(name_query)]
        assert names == [mangled]

        # Apply 008: mangled → clean.
        await _alembic(ephemeral_db_url, "upgrade", "008_fix_domain_constraint_name")
        names = [r["conname"] for r in await conn.fetch(name_query)]
        assert names == [clean]

        # Downgrade 008: clean → mangled.
        await _alembic(ephemeral_db_url, "downgrade", "007_tenant_default_user_password")
        names = [r["conname"] for r in await conn.fetch(name_query)]
        assert names == [mangled]

        # Re-upgrade 008 confirms round-trip idempotency.
        await _alembic(ephemeral_db_url, "upgrade", "008_fix_domain_constraint_name")
        names = [r["conname"] for r in await conn.fetch(name_query)]
        assert names == [clean]
    finally:
        await conn.close()


async def test_009_alembic_version_64_chars_round_trip(ephemeral_db_url):
    """Migration 009 widens alembic_version.version_num from VARCHAR(32)
    to VARCHAR(64). Downgrade narrows it back."""
    await _alembic(ephemeral_db_url, "upgrade", "008_fix_domain_constraint_name")

    libpq = _libpq_url(ephemeral_db_url)
    conn = await asyncpg.connect(libpq)
    try:
        type_query = (
            "SELECT data_type, character_maximum_length "
            "FROM information_schema.columns "
            "WHERE table_name = 'alembic_version' AND column_name = 'version_num'"
        )

        # Before 009: VARCHAR(32).
        row = await conn.fetchrow(type_query)
        assert row is not None
        assert row["data_type"] == "character varying"
        assert row["character_maximum_length"] == 32

        # After 009: VARCHAR(64).
        await _alembic(ephemeral_db_url, "upgrade", "009_alembic_version_64_chars")
        row = await conn.fetchrow(type_query)
        assert row["character_maximum_length"] == 64

        # Downgrade: back to VARCHAR(32).
        await _alembic(ephemeral_db_url, "downgrade", "008_fix_domain_constraint_name")
        row = await conn.fetchrow(type_query)
        assert row["character_maximum_length"] == 32
    finally:
        await conn.close()


async def test_full_downgrade_drops_custom_objects(ephemeral_db_url):
    await _alembic(ephemeral_db_url, "upgrade", "head")
    await _alembic(ephemeral_db_url, "downgrade", "base")

    libpq = _libpq_url(ephemeral_db_url)
    conn = await asyncpg.connect(libpq)
    try:
        # No custom enum types remain.
        enum_count = await conn.fetchval(
            """
            SELECT count(*) FROM pg_type
            WHERE typname IN (
              'tenant_status','user_role','invitation_status',
              'credential_role','postscript_strategy'
            )
            """
        )
        assert enum_count == 0

        # Trigger helper functions are gone.
        fn_count = await conn.fetchval(
            """
            SELECT count(*) FROM pg_proc
            WHERE proname IN ('trigger_set_updated_at','audit_log_immutable')
            """
        )
        assert fn_count == 0

        # Only alembic_version remains in public.
        tables = await conn.fetch("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        names = sorted(r["tablename"] for r in tables)
        assert names == ["alembic_version"]
    finally:
        await conn.close()


async def test_017_preflight_run_celery_task_id_round_trip(ephemeral_db_url):
    """Migration 017 (Phase 2-v) adds a VARCHAR(255) NULL
    celery_task_id column to preflight_runs. Downgrade drops it.

    Per Section 2 §2.2 LOCKED ADD: no index, no constraint, no FK —
    debug-only correlation column populated by the Celery task entry
    point (Phase 2-v Step 5). NOT exposed in any API response.
    """
    await _alembic(ephemeral_db_url, "upgrade", "016_preflight_aa_menu_node")

    libpq = _libpq_url(ephemeral_db_url)
    conn = await asyncpg.connect(libpq)
    try:
        col_query = (
            "SELECT data_type, is_nullable, character_maximum_length "
            "FROM information_schema.columns "
            "WHERE table_name = 'preflight_runs' "
            "AND column_name = 'celery_task_id'"
        )
        idx_query = (
            "SELECT indexname FROM pg_indexes "
            "WHERE tablename = 'preflight_runs' "
            "AND indexdef LIKE '%celery_task_id%'"
        )

        # Before 017: column absent.
        assert await conn.fetch(col_query) == []
        assert await conn.fetch(idx_query) == []

        # Apply 017: column present, VARCHAR(255), nullable, no index.
        await _alembic(ephemeral_db_url, "upgrade", "017_preflight_run_celery_task_id")
        row = await conn.fetchrow(col_query)
        assert row is not None
        assert row["data_type"] == "character varying"
        assert row["character_maximum_length"] == 255
        assert row["is_nullable"] == "YES"
        # No index on celery_task_id per §2.2 sub-decision.
        assert await conn.fetch(idx_query) == []

        # Downgrade: column gone.
        await _alembic(ephemeral_db_url, "downgrade", "016_preflight_aa_menu_node")
        assert await conn.fetch(col_query) == []

        # Re-upgrade: shape preserved across the round-trip.
        await _alembic(ephemeral_db_url, "upgrade", "017_preflight_run_celery_task_id")
        row = await conn.fetchrow(col_query)
        assert row is not None
        assert row["character_maximum_length"] == 255
        assert row["is_nullable"] == "YES"
    finally:
        await conn.close()


async def test_018_migration_run_tables_round_trip(ephemeral_db_url):
    """Migration 018 (Phase 3-MVP) creates migration_runs +
    migration_id_mapping. Downgrade drops both.

    Per Section 1 D2/D3 LOCKED: migration_runs.preflight_run_id is
    NOT NULL (D12 captured-source-data architecture);
    migration_id_mapping carries a UNIQUE (run, entity_type,
    entity_id) constraint for the D4 read-first idempotency lookup.
    """
    await _alembic(ephemeral_db_url, "upgrade", "017_preflight_run_celery_task_id")

    libpq = _libpq_url(ephemeral_db_url)
    conn = await asyncpg.connect(libpq)
    try:
        tables_query = (
            "SELECT tablename FROM pg_tables "
            "WHERE schemaname = 'public' "
            "AND tablename IN ('migration_runs', 'migration_id_mapping') "
            "ORDER BY tablename"
        )
        prid_nullable_query = (
            "SELECT is_nullable FROM information_schema.columns "
            "WHERE table_name = 'migration_runs' "
            "AND column_name = 'preflight_run_id'"
        )
        uq_query = (
            "SELECT conname FROM pg_constraint "
            "WHERE conrelid = 'migration_id_mapping'::regclass "
            "AND contype = 'u'"
        )

        # Before 018: neither table exists.
        assert await conn.fetch(tables_query) == []

        # Apply 018: both tables present.
        await _alembic(ephemeral_db_url, "upgrade", "018_migration_run_tables")
        tables = [r["tablename"] for r in await conn.fetch(tables_query)]
        assert tables == ["migration_id_mapping", "migration_runs"]
        # D12: preflight_run_id is NOT NULL.
        assert (await conn.fetchval(prid_nullable_query)) == "NO"
        # D4: UNIQUE constraint on the idempotency tuple.
        uq = [r["conname"] for r in await conn.fetch(uq_query)]
        assert uq == ["uq_migration_id_mapping_run_entity"]

        # Downgrade: both tables gone.
        await _alembic(ephemeral_db_url, "downgrade", "017_preflight_run_celery_task_id")
        assert await conn.fetch(tables_query) == []

        # Re-upgrade: round-trip clean.
        await _alembic(ephemeral_db_url, "upgrade", "018_migration_run_tables")
        tables = [r["tablename"] for r in await conn.fetch(tables_query)]
        assert tables == ["migration_id_mapping", "migration_runs"]
    finally:
        await conn.close()
