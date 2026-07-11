"""Confirms that audit_log's append-only invariant is enforced at the database
level: UPDATE and DELETE on the table fail with the trigger's RAISE EXCEPTION,
regardless of whether the operation goes through the ORM or raw SQL."""

from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError


async def _insert_audit_row(db_session) -> str:
    """Insert via raw SQL so we don't depend on tenant-scoping fixtures.
    Returns the new row's id as text."""
    row = (
        await db_session.execute(
            text(
                """
                INSERT INTO audit_log (id, action, metadata)
                VALUES (gen_random_uuid(), :action, '{}'::jsonb)
                RETURNING id
                """
            ),
            {"action": f"test.event.{uuid4().hex}"},
        )
    ).scalar_one()
    return str(row)


async def test_audit_log_update_blocked_by_trigger(db_session):
    audit_id = await _insert_audit_row(db_session)
    with pytest.raises(DBAPIError) as exc:
        await db_session.execute(
            text("UPDATE audit_log SET action = 'tampered' WHERE id = :id"),
            {"id": audit_id},
        )
    assert "audit_log is append-only" in str(exc.value)


async def test_audit_log_delete_blocked_by_trigger(db_session):
    audit_id = await _insert_audit_row(db_session)
    with pytest.raises(DBAPIError) as exc:
        await db_session.execute(
            text("DELETE FROM audit_log WHERE id = :id"),
            {"id": audit_id},
        )
    assert "audit_log is append-only" in str(exc.value)


async def test_audit_log_insert_still_allowed(db_session):
    """Sanity: the trigger's BEFORE UPDATE OR DELETE clause means INSERT works."""
    audit_id = await _insert_audit_row(db_session)
    assert audit_id  # non-empty string == row was created
