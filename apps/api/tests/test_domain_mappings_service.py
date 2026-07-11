"""Service-layer tests for domain_mappings.

Three invariants under verification:
1. override-strategy requires destination_postscript
2. same_domain_name=true forces destination=source
3. per-tenant uniqueness on active source_domain

Plus the partial-update / no-audit-on-noop / cross-tenant-isolation
patterns inherited from Phase 1.4d.
"""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text

from app.db.tenant_context import current_tenant_id_var
from app.models.audit_log import AuditLog
from app.services import domain_mappings as domain_mappings_service
from tests.helpers import seed_admin_user, seed_tenant


async def _bootstrap(db_session, slug_prefix: str) -> tuple[UUID, UUID]:
    """File-local convenience: seed_tenant + seed_admin_user + ContextVar set."""
    tid = await seed_tenant(db_session, slug=f"{slug_prefix}-{uuid4().hex[:6]}")
    actor = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)
    return tid, actor


async def _create(
    db_session,
    actor: UUID,
    *,
    source_domain: str = "acme.example.com",
    destination_domain: str | None = None,
    same_domain_name: bool = True,
    postscript_strategy: str = "keep",
    source_postscript: str | None = None,
    destination_postscript: str | None = None,
    notes: str | None = None,
):
    return await domain_mappings_service.create_mapping(
        db_session,
        source_domain=source_domain,
        destination_domain=destination_domain or source_domain,
        same_domain_name=same_domain_name,
        postscript_strategy=postscript_strategy,
        source_postscript=source_postscript,
        destination_postscript=destination_postscript,
        notes=notes,
        created_by_user_id=actor,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )


# ----- list -------------------------------------------------------------------


async def test_list_returns_empty_for_fresh_tenant(db_session):
    await _bootstrap(db_session, "list-empty")
    assert await domain_mappings_service.list_mappings(db_session) == []


async def test_list_returns_alphabetical_by_source_domain(db_session):
    _, actor = await _bootstrap(db_session, "list-alpha")
    await _create(db_session, actor, source_domain="c.example.com")
    await _create(db_session, actor, source_domain="a.example.com")
    await _create(db_session, actor, source_domain="b.example.com")
    listed = await domain_mappings_service.list_mappings(db_session)
    assert [m.source_domain for m in listed] == [
        "a.example.com",
        "b.example.com",
        "c.example.com",
    ]


async def test_list_excludes_soft_deleted(db_session):
    _, actor = await _bootstrap(db_session, "list-deleted")
    m1 = await _create(db_session, actor, source_domain="keep.example.com")
    m2 = await _create(db_session, actor, source_domain="drop.example.com")
    await domain_mappings_service.delete_mapping(
        db_session,
        m2.id,
        deleted_by_user_id=actor,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    listed = await domain_mappings_service.list_mappings(db_session)
    assert [m.id for m in listed] == [m1.id]


async def test_list_cross_tenant_isolation(db_session):
    _, actor_a = await _bootstrap(db_session, "list-iso-a")
    await _create(db_session, actor_a, source_domain="a-only.example.com")
    tid_b = await seed_tenant(db_session, slug=f"list-iso-b-{uuid4().hex[:6]}")
    current_tenant_id_var.set(tid_b)
    assert await domain_mappings_service.list_mappings(db_session) == []


# ----- create -----------------------------------------------------------------


async def test_create_writes_row_and_audit(db_session):
    tid, actor = await _bootstrap(db_session, "cr-row")
    snap = await _create(db_session, actor, source_domain="created.example.com")
    assert snap.source_domain == "created.example.com"

    rows = list(
        await db_session.scalars(
            select(AuditLog).where(AuditLog.action == "domain_mapping.created")
        )
    )
    assert len(rows) == 1
    assert rows[0].tenant_id == tid
    assert rows[0].before_value is None
    assert rows[0].after_value["source_domain"] == "created.example.com"


async def test_create_keep_strategy_allows_null_destination_postscript(db_session):
    _, actor = await _bootstrap(db_session, "cr-keep-null")
    snap = await _create(
        db_session,
        actor,
        source_domain="keep.example.com",
        postscript_strategy="keep",
        destination_postscript=None,
    )
    assert snap.destination_postscript is None


async def test_create_override_strategy_requires_destination_postscript(db_session):
    _, actor = await _bootstrap(db_session, "cr-override-fail")
    with pytest.raises(ValueError, match="destination_postscript is required"):
        await _create(
            db_session,
            actor,
            source_domain="override.example.com",
            postscript_strategy="override",
            destination_postscript=None,
        )


async def test_create_same_domain_name_true_overrides_destination(db_session):
    _, actor = await _bootstrap(db_session, "cr-same-domain")
    snap = await _create(
        db_session,
        actor,
        source_domain="acme.example.com",
        destination_domain="DIFFERENT.example.com",  # ignored when same_domain_name=true
        same_domain_name=True,
    )
    assert snap.destination_domain == "acme.example.com"


async def test_create_duplicate_source_in_active_raises_value_error(db_session):
    _, actor = await _bootstrap(db_session, "cr-dup")
    await _create(db_session, actor, source_domain="dup.example.com")
    with pytest.raises(ValueError, match="already exists"):
        await _create(db_session, actor, source_domain="dup.example.com")


async def test_create_after_soft_delete_succeeds(db_session):
    _, actor = await _bootstrap(db_session, "cr-after-del")
    m = await _create(db_session, actor, source_domain="resurrect.example.com")
    await domain_mappings_service.delete_mapping(
        db_session,
        m.id,
        deleted_by_user_id=actor,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    fresh = await _create(db_session, actor, source_domain="resurrect.example.com")
    assert fresh.id != m.id


# ----- get --------------------------------------------------------------------


async def test_get_returns_mapping(db_session):
    _, actor = await _bootstrap(db_session, "get-ok")
    m = await _create(db_session, actor, source_domain="get.example.com")
    got = await domain_mappings_service.get_mapping(db_session, m.id)
    assert got is not None
    assert got.id == m.id


async def test_get_returns_none_for_soft_deleted(db_session):
    _, actor = await _bootstrap(db_session, "get-deleted")
    m = await _create(db_session, actor, source_domain="gone.example.com")
    await domain_mappings_service.delete_mapping(
        db_session,
        m.id,
        deleted_by_user_id=actor,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    assert await domain_mappings_service.get_mapping(db_session, m.id) is None


async def test_get_returns_none_cross_tenant(db_session):
    _, actor_a = await _bootstrap(db_session, "get-iso-a")
    m = await _create(db_session, actor_a, source_domain="a.example.com")
    tid_b = await seed_tenant(db_session, slug=f"get-iso-b-{uuid4().hex[:6]}")
    current_tenant_id_var.set(tid_b)
    assert await domain_mappings_service.get_mapping(db_session, m.id) is None


# ----- update -----------------------------------------------------------------


async def test_update_partial_only_changes_specified_fields(db_session):
    _, actor = await _bootstrap(db_session, "upd-partial")
    m = await _create(
        db_session,
        actor,
        source_domain="upd.example.com",
        notes="original",
    )
    updated = await domain_mappings_service.update_mapping(
        db_session,
        m.id,
        updates={"notes": "changed"},
        actor_user_id=actor,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    assert updated is not None
    assert updated.notes == "changed"
    assert updated.source_domain == "upd.example.com"


async def test_update_writes_audit_with_correct_changed_fields(db_session):
    _, actor = await _bootstrap(db_session, "upd-audit")
    m = await _create(
        db_session,
        actor,
        source_domain="a-cf.example.com",
        same_domain_name=False,
        destination_domain="b.example.com",
        postscript_strategy="keep",
    )
    await domain_mappings_service.update_mapping(
        db_session,
        m.id,
        updates={"notes": "added", "destination_domain": "c.example.com"},
        actor_user_id=actor,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    rows = list(
        await db_session.scalars(
            select(AuditLog).where(AuditLog.action == "domain_mapping.updated")
        )
    )
    assert len(rows) == 1
    assert rows[0].audit_metadata == {"changed_fields": ["destination_domain", "notes"]}


async def test_update_no_change_writes_no_audit(db_session):
    _, actor = await _bootstrap(db_session, "upd-noop")
    m = await _create(
        db_session,
        actor,
        source_domain="noop.example.com",
        notes="same",
    )
    await domain_mappings_service.update_mapping(
        db_session,
        m.id,
        updates={"notes": "same"},
        actor_user_id=actor,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    rows = list(
        await db_session.scalars(
            select(AuditLog).where(AuditLog.action == "domain_mapping.updated")
        )
    )
    assert rows == []


async def test_update_empty_dict_writes_no_audit(db_session):
    _, actor = await _bootstrap(db_session, "upd-empty")
    m = await _create(db_session, actor, source_domain="empty.example.com")
    await domain_mappings_service.update_mapping(
        db_session,
        m.id,
        updates={},
        actor_user_id=actor,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    rows = list(
        await db_session.scalars(
            select(AuditLog).where(AuditLog.action == "domain_mapping.updated")
        )
    )
    assert rows == []


async def test_update_unknown_field_raises_value_error(db_session):
    _, actor = await _bootstrap(db_session, "upd-unknown")
    m = await _create(db_session, actor, source_domain="u.example.com")
    with pytest.raises(ValueError, match="unknown fields"):
        await domain_mappings_service.update_mapping(
            db_session,
            m.id,
            updates={"bogus_field": "x"},
            actor_user_id=actor,
            actor_role="tenant_user",
            ip=None,
            user_agent=None,
        )


async def test_update_explicit_null_on_nullable_field_clears_it(db_session):
    _, actor = await _bootstrap(db_session, "upd-null-ok")
    m = await _create(
        db_session,
        actor,
        source_domain="null-ok.example.com",
        notes="will-be-cleared",
    )
    updated = await domain_mappings_service.update_mapping(
        db_session,
        m.id,
        updates={"notes": None},
        actor_user_id=actor,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    assert updated is not None
    assert updated.notes is None


async def test_update_explicit_null_on_non_nullable_raises_value_error(db_session):
    _, actor = await _bootstrap(db_session, "upd-null-fail")
    m = await _create(db_session, actor, source_domain="strict.example.com")
    with pytest.raises(ValueError, match="cannot set non-nullable"):
        await domain_mappings_service.update_mapping(
            db_session,
            m.id,
            updates={"source_domain": None},
            actor_user_id=actor,
            actor_role="tenant_user",
            ip=None,
            user_agent=None,
        )


async def test_update_switch_to_override_without_destination_raises(db_session):
    _, actor = await _bootstrap(db_session, "upd-strategy-fail")
    m = await _create(
        db_session,
        actor,
        source_domain="strat.example.com",
        postscript_strategy="keep",
        destination_postscript=None,
    )
    with pytest.raises(ValueError, match="destination_postscript is required"):
        await domain_mappings_service.update_mapping(
            db_session,
            m.id,
            updates={"postscript_strategy": "override"},
            actor_user_id=actor,
            actor_role="tenant_user",
            ip=None,
            user_agent=None,
        )


async def test_update_same_domain_true_forces_destination_to_source(db_session):
    _, actor = await _bootstrap(db_session, "upd-same-domain")
    m = await _create(
        db_session,
        actor,
        source_domain="acme.example.com",
        same_domain_name=False,
        destination_domain="other.example.com",
    )
    updated = await domain_mappings_service.update_mapping(
        db_session,
        m.id,
        updates={"same_domain_name": True},
        actor_user_id=actor,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    assert updated is not None
    assert updated.destination_domain == "acme.example.com"

    rows = list(
        await db_session.scalars(
            select(AuditLog).where(AuditLog.action == "domain_mapping.updated")
        )
    )
    assert rows[0].audit_metadata == {"changed_fields": ["destination_domain", "same_domain_name"]}


async def test_update_changing_source_to_existing_active_raises_value_error(db_session):
    _, actor = await _bootstrap(db_session, "upd-dup")
    await _create(db_session, actor, source_domain="taken.example.com")
    m2 = await _create(db_session, actor, source_domain="free.example.com")
    with pytest.raises(ValueError, match="already exists"):
        await domain_mappings_service.update_mapping(
            db_session,
            m2.id,
            updates={"source_domain": "taken.example.com"},
            actor_user_id=actor,
            actor_role="tenant_user",
            ip=None,
            user_agent=None,
        )


async def test_update_changing_source_to_inactive_succeeds(db_session):
    _, actor = await _bootstrap(db_session, "upd-after-del")
    m1 = await _create(db_session, actor, source_domain="old.example.com")
    await domain_mappings_service.delete_mapping(
        db_session,
        m1.id,
        deleted_by_user_id=actor,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    m2 = await _create(db_session, actor, source_domain="new.example.com")
    updated = await domain_mappings_service.update_mapping(
        db_session,
        m2.id,
        updates={"source_domain": "old.example.com"},
        actor_user_id=actor,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    assert updated is not None
    assert updated.source_domain == "old.example.com"


async def test_update_returns_none_for_missing(db_session):
    _, actor = await _bootstrap(db_session, "upd-missing")
    result = await domain_mappings_service.update_mapping(
        db_session,
        uuid4(),
        updates={"notes": "x"},
        actor_user_id=actor,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    assert result is None


async def test_update_returns_none_for_cross_tenant(db_session):
    _, actor_a = await _bootstrap(db_session, "upd-iso-a")
    m = await _create(db_session, actor_a, source_domain="a-only.example.com")
    tid_b = await seed_tenant(db_session, slug=f"upd-iso-b-{uuid4().hex[:6]}")
    current_tenant_id_var.set(tid_b)
    result = await domain_mappings_service.update_mapping(
        db_session,
        m.id,
        updates={"notes": "x"},
        actor_user_id=actor_a,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    assert result is None


# ----- delete -----------------------------------------------------------------


async def test_delete_sets_deleted_at_and_writes_audit(db_session):
    _, actor = await _bootstrap(db_session, "del-ok")
    m = await _create(db_session, actor, source_domain="del.example.com")
    ok = await domain_mappings_service.delete_mapping(
        db_session,
        m.id,
        deleted_by_user_id=actor,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    assert ok is True

    deleted_at = await db_session.execute(
        text("SELECT deleted_at FROM domain_mappings WHERE id = :id"),
        {"id": m.id},
    )
    assert deleted_at.scalar_one() is not None

    rows = list(
        await db_session.scalars(
            select(AuditLog).where(AuditLog.action == "domain_mapping.deleted")
        )
    )
    assert len(rows) == 1
    assert rows[0].before_value["source_domain"] == "del.example.com"
    assert "deleted_at" in rows[0].after_value


async def test_delete_idempotent_returns_false(db_session):
    _, actor = await _bootstrap(db_session, "del-twice")
    m = await _create(db_session, actor, source_domain="twice.example.com")
    assert (
        await domain_mappings_service.delete_mapping(
            db_session,
            m.id,
            deleted_by_user_id=actor,
            actor_role="tenant_user",
            ip=None,
            user_agent=None,
        )
        is True
    )
    assert (
        await domain_mappings_service.delete_mapping(
            db_session,
            m.id,
            deleted_by_user_id=actor,
            actor_role="tenant_user",
            ip=None,
            user_agent=None,
        )
        is False
    )

    rows = list(
        await db_session.scalars(
            select(AuditLog).where(AuditLog.action == "domain_mapping.deleted")
        )
    )
    assert len(rows) == 1


async def test_delete_cross_tenant_returns_false(db_session):
    _, actor_a = await _bootstrap(db_session, "del-iso-a")
    m = await _create(db_session, actor_a, source_domain="a-only.example.com")
    tid_b = await seed_tenant(db_session, slug=f"del-iso-b-{uuid4().hex[:6]}")
    current_tenant_id_var.set(tid_b)
    assert (
        await domain_mappings_service.delete_mapping(
            db_session,
            m.id,
            deleted_by_user_id=actor_a,
            actor_role="tenant_user",
            ip=None,
            user_agent=None,
        )
        is False
    )


# ----- tenant-context guards --------------------------------------------------


async def test_service_raises_when_tenant_context_missing(db_session):
    with pytest.raises(RuntimeError, match="without tenant context"):
        await domain_mappings_service.list_mappings(db_session)
