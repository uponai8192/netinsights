"""Phase 3-MVP Step 2 — unit tests for the migration ID-mapping helpers.

Three tests exercising ``get_destination_id`` + ``record_mapping``
without touching live HTTP:
  - lookup miss returns None
  - record + read-back round-trip + invalid-action rejection
  - UNIQUE (run, type, source) constraint behavior

``poll_until_queryable`` is NOT unit-tested here — it is tightly
coupled to NetSapiens HTTP forced-sync timing and is exercised live
at Step 3 (first write). Mocking the poll loop without the real
timing semantics would be low-value.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.models.migration_id_mapping import MigrationIdMapping
from app.models.migration_run import MigrationRun
from app.services.migration._helpers import (
    get_destination_id,
    record_mapping,
    translate_dial_rule_host,
)
from tests.test_migration_models import _seed_fk_chain


async def _seed_run(db_session, *, slug: str):
    """Seed the FK chain + a MigrationRun. Returns ``(tenant_id, run_id)``.

    NOTE: ``_seed_fk_chain`` calls ``current_tenant_id_var.set(...)`` —
    after this returns, the tenant context is the freshly-seeded
    tenant. A test that calls ``_seed_run`` twice ends up with the
    context pointing at the SECOND tenant; ORM SELECTs then filter
    (via do_orm_execute) to that tenant only. Tests that need two
    runs visible to one query must keep them under a single tenant
    (see ``_seed_two_runs_one_tenant``).
    """
    tid, mapping_id, preflight_run_id = await _seed_fk_chain(db_session, slug=slug)
    run = MigrationRun(
        tenant_id=tid,
        mapping_id=mapping_id,
        preflight_run_id=preflight_run_id,
        status="running",
    )
    db_session.add(run)
    await db_session.flush()
    return tid, run.id


async def _seed_two_runs_one_tenant(db_session, *, slug: str):
    """Seed ONE tenant + FK chain, then TWO MigrationRuns under it.

    Returns ``(tenant_id, run_a_id, run_b_id)``. Both runs share the
    tenant so a single query sees both — the tenant context stays
    fixed (one ``_seed_fk_chain`` call). The UNIQUE constraint on
    migration_id_mapping is ``(run, type, source_id)`` — tenant_id is
    NOT part of it, so two runs under one tenant fully exercise the
    cross-run non-collision case.
    """
    tid, mapping_id, preflight_run_id = await _seed_fk_chain(db_session, slug=slug)
    run_a = MigrationRun(
        tenant_id=tid,
        mapping_id=mapping_id,
        preflight_run_id=preflight_run_id,
        status="running",
    )
    run_b = MigrationRun(
        tenant_id=tid,
        mapping_id=mapping_id,
        preflight_run_id=preflight_run_id,
        status="running",
    )
    db_session.add_all([run_a, run_b])
    await db_session.flush()
    return tid, run_a.id, run_b.id


async def test_get_destination_id_returns_none_when_not_mapped(db_session):
    """get_destination_id returns None when no mapping row exists for
    the (run, entity_type, source_id) tuple — the D4 read-first
    'entity not yet written' signal.
    """
    _tid, run_id = await _seed_run(db_session, slug=f"gdi-{uuid4().hex[:6]}")

    result = await get_destination_id(db_session, run_id, "user", "2000")
    assert result is None


async def test_record_mapping_creates_row_with_correct_fields(db_session):
    """record_mapping persists a row with all fields set; a follow-up
    get_destination_id returns the recorded destination id. An invalid
    idempotency_action is rejected with ValueError.
    """
    tid, run_id = await _seed_run(db_session, slug=f"rm-{uuid4().hex[:6]}")

    mapping = await record_mapping(
        db_session,
        tenant_id=tid,
        migration_run_id=run_id,
        source_entity_type="user",
        source_entity_id="ext-2000",
        destination_entity_id="dest-uuid-abc",
        idempotency_action="created",
    )
    assert mapping.id is not None

    row = await db_session.scalar(
        select(MigrationIdMapping).where(MigrationIdMapping.id == mapping.id)
    )
    assert row is not None
    assert row.migration_run_id == run_id
    assert row.source_entity_type == "user"
    assert row.source_entity_id == "ext-2000"
    assert row.destination_entity_id == "dest-uuid-abc"
    assert row.idempotency_action == "created"
    assert row.created_at is not None

    # The recorded mapping is now resolvable via get_destination_id.
    looked_up = await get_destination_id(db_session, run_id, "user", "ext-2000")
    assert looked_up == "dest-uuid-abc"

    # Invalid idempotency_action → ValueError, no row written.
    with pytest.raises(ValueError, match="idempotency_action"):
        await record_mapping(
            db_session,
            tenant_id=tid,
            migration_run_id=run_id,
            source_entity_type="user",
            source_entity_id="ext-9999",
            destination_entity_id="dest-x",
            idempotency_action="bogus",
        )


async def test_record_mapping_unique_constraint_per_run_type_source(db_session):
    """The UNIQUE (run, entity_type, source_id) constraint:
      - same source_id, different entity_type → no collision
      - same (type, source_id), different run → no collision
      - duplicate (run, entity_type, source_id) → IntegrityError

    The two non-colliding cases are asserted FIRST. The duplicate
    attempt is the TERMINAL action: a flush failure poisons the
    session transaction, so nothing runs after it (the db_session
    fixture rolls back at teardown).

    Both runs are seeded under ONE tenant so the tenant context
    stays fixed and a single ORM SELECT (filtered by do_orm_execute)
    sees both runs' mapping rows.
    """
    tid, run_a, run_b = await _seed_two_runs_one_tenant(db_session, slug=f"uq-{uuid4().hex[:6]}")

    # Baseline: (run_a, user, ext-2000).
    await record_mapping(
        db_session,
        tenant_id=tid,
        migration_run_id=run_a,
        source_entity_type="user",
        source_entity_id="ext-2000",
        destination_entity_id="dest-user",
        idempotency_action="created",
    )
    # Same source_id, DIFFERENT entity_type — no collision.
    await record_mapping(
        db_session,
        tenant_id=tid,
        migration_run_id=run_a,
        source_entity_type="device",
        source_entity_id="ext-2000",
        destination_entity_id="dest-device",
        idempotency_action="created",
    )
    # Same (entity_type, source_id) under a DIFFERENT run — no collision.
    await record_mapping(
        db_session,
        tenant_id=tid,
        migration_run_id=run_b,
        source_entity_type="user",
        source_entity_id="ext-2000",
        destination_entity_id="dest-user-run-b",
        idempotency_action="created",
    )

    rows = list(
        await db_session.scalars(
            select(MigrationIdMapping).where(
                MigrationIdMapping.migration_run_id.in_([run_a, run_b])
            )
        )
    )
    assert len(rows) == 3

    # Terminal: duplicate (run_a, user, ext-2000) → UNIQUE violation
    # at flush. No assertions follow — the flush failure poisons the
    # session transaction.
    with pytest.raises(IntegrityError):
        await record_mapping(
            db_session,
            tenant_id=tid,
            migration_run_id=run_a,
            source_entity_type="user",
            source_entity_id="ext-2000",
            destination_entity_id="dest-dup",
            idempotency_action="created",
        )
    await db_session.rollback()


# ---------------------------------------------------------------------------
# translate_dial_rule_host — pure helper, no DB
# ---------------------------------------------------------------------------


def test_translate_dial_rule_host_rewrites_exact_match():
    val, warn = translate_dial_rule_host(
        "abc.com", source_domain="abc.com", dest_domain="abc.com.myvoip"
    )
    assert val == "abc.com.myvoip"
    assert warn is None


def test_translate_dial_rule_host_is_case_insensitive():
    val, warn = translate_dial_rule_host(
        "ABC.COM", source_domain="abc.com", dest_domain="abc.com.myvoip"
    )
    assert val == "abc.com.myvoip"
    assert warn is None


def test_translate_dial_rule_host_rewrites_substring():
    """Embedded source-domain reference (e.g., a SIP URI) gets rewritten
    in-place to point at the destination domain."""
    val, warn = translate_dial_rule_host(
        "sip:start@abc.com",
        source_domain="abc.com",
        dest_domain="abc.com.myvoip",
    )
    assert val == "sip:start@abc.com.myvoip"
    assert warn is None


def test_translate_dial_rule_host_passes_through_macros():
    """``<OwnDomain>`` and ``[*]`` are NetSapiens-resolved at call time
    and must not be rewritten."""
    for macro in ("<OwnDomain>", "<OwnSite><OwnDomain>", "[*]"):
        val, warn = translate_dial_rule_host(
            macro, source_domain="abc.com", dest_domain="abc.com.myvoip"
        )
        assert val == macro
        assert warn is None


def test_translate_dial_rule_host_warns_on_cross_domain():
    """A literal host that doesn't reference the source domain is left
    alone and surfaces a MANUAL ACTION warning string."""
    val, warn = translate_dial_rule_host(
        "other-tenant.example",
        source_domain="abc.com",
        dest_domain="abc.com.myvoip",
    )
    assert val == "other-tenant.example"
    assert warn is not None
    assert "does not reference source domain" in warn


def test_translate_dial_rule_host_passes_through_empty_and_none():
    for empty in ("", None):
        val, warn = translate_dial_rule_host(
            empty, source_domain="abc.com", dest_domain="abc.com.myvoip"
        )
        assert val == empty
        assert warn is None
