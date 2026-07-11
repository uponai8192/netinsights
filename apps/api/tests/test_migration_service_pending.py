"""Service-level tests for create_pending_migration_run.

Exercises the validation logic that protects the POST endpoint:
preflight existence + completed status, mapping with destination
credential, and concurrent-migration block. The router itself is
thin glue over this helper — these tests cover the contract.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import text

from app.models.migration_run import MigrationRun
from app.services.migration import (
    MigrationAlreadyInProgress,
    MigrationMappingMisconfigured,
    MigrationPreflightNotComplete,
    MigrationPreflightNotFound,
    create_pending_migration_run,
)
from tests.test_migration_models import _seed_fk_chain


async def _seed_destination_credential(db_session, *, tenant_id, actor_id):
    """Insert a second platform credential and return its id, for use
    as the mapping's destination credential. Mirrors the source-cred
    insert in _seed_fk_chain (role='destination' instead of 'source')."""
    cred_id = uuid4()
    await db_session.execute(
        text(
            """
            INSERT INTO platform_credentials
              (id, tenant_id, label, role, base_url, auth_method,
               encrypted_dek, encrypted_payload, iv, auth_tag,
               created_by_user_id)
            VALUES (:id, :tid, 'Phase 4 Dest Smoke', 'destination',
                    'https://portal.dest.example.com/ns-api/v2',
                    'oauth2_password_grant',
                    :blob, :blob, :iv, :tag, :uid)
            """
        ),
        {
            "id": cred_id,
            "tid": tenant_id,
            "blob": b"x" * 16,
            "iv": b"x" * 12,
            "tag": b"x" * 16,
            "uid": actor_id,
        },
    )
    await db_session.flush()
    return cred_id


async def _attach_destination_credential(db_session, *, mapping_id, cred_id):
    """Set the mapping's destination_credential_id."""
    await db_session.execute(
        text("UPDATE domain_mappings SET destination_credential_id = :cred WHERE id = :id"),
        {"cred": cred_id, "id": mapping_id},
    )
    await db_session.flush()


async def _get_actor_id(db_session, *, tenant_id):
    """Look up the seeded admin user's id (cross-tenant; tenant_id is
    NULL on uponai_admin rows per helpers.seed_admin_user)."""
    row = await db_session.execute(text("SELECT id FROM users WHERE role = 'uponai_admin' LIMIT 1"))
    return row.scalar_one()


async def test_create_pending_migration_run_happy_path(db_session):
    """Preflight completed + mapping has destination cred + no in-flight
    migration → returns a pending MigrationRun row."""
    tid, mapping_id, pf_run_id = await _seed_fk_chain(db_session, slug=f"mp-ok-{uuid4().hex[:6]}")
    actor = await _get_actor_id(db_session, tenant_id=tid)
    dest_cred = await _seed_destination_credential(db_session, tenant_id=tid, actor_id=actor)
    await _attach_destination_credential(db_session, mapping_id=mapping_id, cred_id=dest_cred)

    run = await create_pending_migration_run(db_session, preflight_run_id=pf_run_id)
    assert run.status == "pending"
    assert run.mapping_id == mapping_id
    assert run.preflight_run_id == pf_run_id
    assert run.tenant_id == tid
    assert run.started_at is None  # task transitions it later


async def test_create_pending_migration_run_404_when_preflight_missing(db_session):
    """An unknown preflight_run_id raises MigrationPreflightNotFound
    (router translates to HTTP 404)."""
    await _seed_fk_chain(db_session, slug=f"mp-nf-{uuid4().hex[:6]}")
    with pytest.raises(MigrationPreflightNotFound):
        await create_pending_migration_run(db_session, preflight_run_id=uuid4())


async def test_create_pending_migration_run_400_when_preflight_not_completed(db_session):
    """A preflight in 'running' (or pending/failed) status must NOT be
    migrated — raises MigrationPreflightNotComplete (router → HTTP 400)."""
    tid, mapping_id, pf_run_id = await _seed_fk_chain(db_session, slug=f"mp-nc-{uuid4().hex[:6]}")
    actor = await _get_actor_id(db_session, tenant_id=tid)
    dest_cred = await _seed_destination_credential(db_session, tenant_id=tid, actor_id=actor)
    await _attach_destination_credential(db_session, mapping_id=mapping_id, cred_id=dest_cred)
    # Demote the preflight_run status to 'running'.
    await db_session.execute(
        text("UPDATE preflight_runs SET status = 'running' WHERE id = :id"),
        {"id": pf_run_id},
    )
    await db_session.flush()

    with pytest.raises(MigrationPreflightNotComplete):
        await create_pending_migration_run(db_session, preflight_run_id=pf_run_id)


async def test_create_pending_migration_run_400_when_destination_cred_missing(db_session):
    """A mapping without destination_credential_id raises
    MigrationMappingMisconfigured (router → HTTP 400)."""
    _tid, _mapping_id, pf_run_id = await _seed_fk_chain(db_session, slug=f"mp-mc-{uuid4().hex[:6]}")
    # _seed_fk_chain leaves destination_credential_id NULL by default.
    with pytest.raises(MigrationMappingMisconfigured):
        await create_pending_migration_run(db_session, preflight_run_id=pf_run_id)


async def test_create_pending_migration_run_409_when_another_in_flight(db_session):
    """If a MigrationRun for the same mapping is pending OR running,
    a second create raises MigrationAlreadyInProgress (router → 409)."""
    tid, mapping_id, pf_run_id = await _seed_fk_chain(db_session, slug=f"mp-ip-{uuid4().hex[:6]}")
    actor = await _get_actor_id(db_session, tenant_id=tid)
    dest_cred = await _seed_destination_credential(db_session, tenant_id=tid, actor_id=actor)
    await _attach_destination_credential(db_session, mapping_id=mapping_id, cred_id=dest_cred)
    # Seed an in-flight run.
    db_session.add(
        MigrationRun(
            tenant_id=tid,
            mapping_id=mapping_id,
            preflight_run_id=pf_run_id,
            status="running",
        )
    )
    await db_session.flush()

    with pytest.raises(MigrationAlreadyInProgress):
        await create_pending_migration_run(db_session, preflight_run_id=pf_run_id)


async def test_create_pending_migration_run_succeeds_after_completed_run(db_session):
    """A previously-completed migration does NOT block a new one for
    the same mapping (re-migration is supported and idempotent)."""
    tid, mapping_id, pf_run_id = await _seed_fk_chain(db_session, slug=f"mp-redo-{uuid4().hex[:6]}")
    actor = await _get_actor_id(db_session, tenant_id=tid)
    dest_cred = await _seed_destination_credential(db_session, tenant_id=tid, actor_id=actor)
    await _attach_destination_credential(db_session, mapping_id=mapping_id, cred_id=dest_cred)
    # Seed a completed prior run.
    db_session.add(
        MigrationRun(
            tenant_id=tid,
            mapping_id=mapping_id,
            preflight_run_id=pf_run_id,
            status="completed",
        )
    )
    await db_session.flush()

    run = await create_pending_migration_run(db_session, preflight_run_id=pf_run_id)
    assert run.status == "pending"
