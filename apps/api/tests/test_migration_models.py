"""Phase 3-MVP Step 1 — foundation smoke tests for the write-layer ORMs.

Three ORM-level tests for MigrationRun + MigrationIdMapping:
  - MigrationRun basic create + defaults.
  - MigrationIdMapping create + (run, entity_type, entity_id) lookup.
  - MigrationIdMapping UNIQUE constraint behavior.

Schema-level coverage that does not exercise the (not-yet-written)
migration orchestrator. The migration round-trip test lives in
tests/test_migrations.py (test_018_migration_run_tables_round_trip).
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app.db.tenant_context import current_tenant_id_var
from app.models.migration_id_mapping import MigrationIdMapping
from app.models.migration_run import MigrationRun
from tests.helpers import seed_admin_user, seed_tenant


async def _seed_fk_chain(db_session, *, slug: str):
    """Seed tenant + admin + credential + mapping + preflight_run.

    Returns ``(tenant_id, mapping_id, preflight_run_id)`` — the three
    FK targets MigrationRun requires.
    """
    tid = await seed_tenant(db_session, slug=slug)
    actor = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)

    cred_id = uuid4()
    await db_session.execute(
        text(
            """
            INSERT INTO platform_credentials
              (id, tenant_id, label, role, base_url, auth_method,
               encrypted_dek, encrypted_payload, iv, auth_tag,
               created_by_user_id)
            VALUES (:id, :tid, 'Phase 3 Smoke', 'source',
                    'https://portal.example.com/ns-api/v2',
                    'oauth2_password_grant',
                    :blob, :blob, :iv, :tag, :uid)
            """
        ),
        {
            "id": cred_id,
            "tid": tid,
            "blob": b"x" * 16,
            "iv": b"x" * 12,
            "tag": b"x" * 16,
            "uid": actor,
        },
    )
    mapping_id = uuid4()
    await db_session.execute(
        text(
            """
            INSERT INTO domain_mappings
              (id, tenant_id, source_domain, destination_domain,
               same_domain_name, postscript_strategy, source_credential_id,
               created_by_user_id)
            VALUES (:id, :tid, :sd, :sd, true, 'keep', :cred, :uid)
            """
        ),
        {
            "id": mapping_id,
            "tid": tid,
            "sd": f"{slug}.test",
            "cred": cred_id,
            "uid": actor,
        },
    )
    preflight_run_id = uuid4()
    await db_session.execute(
        text(
            "INSERT INTO preflight_runs (id, tenant_id, mapping_id, status, warnings) "
            "VALUES (:id, :tid, :mid, 'completed', '[]'::jsonb)"
        ),
        {"id": preflight_run_id, "tid": tid, "mid": mapping_id},
    )
    await db_session.flush()
    return tid, mapping_id, preflight_run_id


async def test_migration_run_basic_create(db_session):
    """A MigrationRun persists with required FKs + status; defaults
    apply (warnings=[], report=None, started_at/completed_at=None,
    created_at/updated_at server-populated).
    """
    tid, mapping_id, preflight_run_id = await _seed_fk_chain(
        db_session, slug=f"mrun-{uuid4().hex[:6]}"
    )

    run = MigrationRun(
        tenant_id=tid,
        mapping_id=mapping_id,
        preflight_run_id=preflight_run_id,
        status="pending",
    )
    db_session.add(run)
    await db_session.flush()

    fetched = await db_session.scalar(select(MigrationRun).where(MigrationRun.id == run.id))
    assert fetched is not None
    assert fetched.status == "pending"
    assert fetched.preflight_run_id == preflight_run_id
    assert fetched.mapping_id == mapping_id
    # Defaults.
    assert fetched.warnings == []
    assert fetched.report is None
    assert fetched.started_at is None
    assert fetched.completed_at is None
    assert fetched.error_message is None
    # Server-populated timestamps.
    assert fetched.created_at is not None
    assert fetched.updated_at is not None


async def test_migration_id_mapping_basic_create_and_lookup(db_session):
    """A MigrationIdMapping persists and is retrievable by the
    (migration_run_id, source_entity_type, source_entity_id) tuple —
    the D4 read-first idempotency lookup shape.
    """
    tid, mapping_id, preflight_run_id = await _seed_fk_chain(
        db_session, slug=f"midmap-{uuid4().hex[:6]}"
    )
    run = MigrationRun(
        tenant_id=tid,
        mapping_id=mapping_id,
        preflight_run_id=preflight_run_id,
        status="running",
    )
    db_session.add(run)
    await db_session.flush()

    mapping_row = MigrationIdMapping(
        tenant_id=tid,
        migration_run_id=run.id,
        source_entity_type="user",
        source_entity_id="2000",
        destination_entity_id="2000",
        idempotency_action="created",
    )
    db_session.add(mapping_row)
    await db_session.flush()

    found = await db_session.scalar(
        select(MigrationIdMapping).where(
            MigrationIdMapping.migration_run_id == run.id,
            MigrationIdMapping.source_entity_type == "user",
            MigrationIdMapping.source_entity_id == "2000",
        )
    )
    assert found is not None
    assert found.destination_entity_id == "2000"
    assert found.idempotency_action == "created"
    assert found.created_at is not None


async def test_migration_id_mapping_unique_constraint(db_session):
    """UNIQUE (migration_run_id, source_entity_type, source_entity_id):
    a duplicate (run, type, id) tuple is rejected; a different
    entity_type with the same entity_id does NOT collide.
    """
    tid, mapping_id, preflight_run_id = await _seed_fk_chain(
        db_session, slug=f"uq-{uuid4().hex[:6]}"
    )
    run = MigrationRun(
        tenant_id=tid,
        mapping_id=mapping_id,
        preflight_run_id=preflight_run_id,
        status="running",
    )
    db_session.add(run)
    await db_session.flush()

    db_session.add(
        MigrationIdMapping(
            tenant_id=tid,
            migration_run_id=run.id,
            source_entity_type="user",
            source_entity_id="2000",
            destination_entity_id="2000",
            idempotency_action="created",
        )
    )
    await db_session.flush()

    # Same (run, 'user', '2000') → UNIQUE violation.
    db_session.add(
        MigrationIdMapping(
            tenant_id=tid,
            migration_run_id=run.id,
            source_entity_type="user",
            source_entity_id="2000",
            destination_entity_id="2000-dup",
            idempotency_action="created",
        )
    )
    with pytest.raises(IntegrityError):
        await db_session.flush()
    await db_session.rollback()

    # Re-seed (the rollback discarded everything) and verify a
    # different entity_type with the same entity_id does NOT collide.
    tid, mapping_id, preflight_run_id = await _seed_fk_chain(
        db_session, slug=f"uq2-{uuid4().hex[:6]}"
    )
    run = MigrationRun(
        tenant_id=tid,
        mapping_id=mapping_id,
        preflight_run_id=preflight_run_id,
        status="running",
    )
    db_session.add(run)
    await db_session.flush()
    db_session.add(
        MigrationIdMapping(
            tenant_id=tid,
            migration_run_id=run.id,
            source_entity_type="user",
            source_entity_id="2000",
            destination_entity_id="2000",
            idempotency_action="created",
        )
    )
    db_session.add(
        MigrationIdMapping(
            tenant_id=tid,
            migration_run_id=run.id,
            source_entity_type="device",
            source_entity_id="2000",  # same id, different type — no collision
            destination_entity_id="dev-2000",
            idempotency_action="created",
        )
    )
    await db_session.flush()  # must not raise

    rows = list(
        await db_session.scalars(
            select(MigrationIdMapping).where(MigrationIdMapping.migration_run_id == run.id)
        )
    )
    assert len(rows) == 2
    assert {r.source_entity_type for r in rows} == {"user", "device"}
