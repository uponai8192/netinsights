"""ORM-layer defensive smoke tests for Phase 2-iii.5 + 2-v schemas.

Schema-level constraint behavior that ORM tests can verify without
exercising the full service-layer capture chain. Per Section 6 §6.6
AP-S6-1: catches FK/cascade regressions early at Step 1's gate
instead of waiting for Cat E/F integration tests in Steps 7+ to
surface them.
"""

from __future__ import annotations

from uuid import uuid4

from sqlalchemy import select, text

from app.db.tenant_context import current_tenant_id_var
from app.models.preflight_auto_attendant_menu_node import (
    PreflightAutoAttendantMenuNode,
)
from app.models.preflight_run import PreflightRun
from tests.helpers import seed_admin_user, seed_tenant


async def test_preflight_auto_attendant_menu_node_self_fk_cascades_on_parent_delete(
    db_session,
):
    """Per Section 1 D7: parent_auto_attendant_menu_node_id self-FK has
    ON DELETE CASCADE. Deleting a parent menu node should automatically
    delete its entire subtree.

    Defensive guard per S6-L1 audit: catches FK / cascade-mode regression
    in migration 016 without waiting for Cat E/F integration tests in
    Steps 7+ to surface it.
    """
    # ---- Seed the FK chain: tenant → run → domain → AA → menu nodes ----
    tid = await seed_tenant(db_session, slug=f"cascade-{uuid4().hex[:6]}")
    actor = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)

    # Minimum FK chain via raw SQL — service layer is out-of-scope for
    # this schema-level test. Mirrors the pattern from Phase 2-iv.2's
    # test_compound_check_rejects_invalid_row_shape_at_db_layer.
    cred_id = uuid4()
    await db_session.execute(
        text(
            """
            INSERT INTO platform_credentials
              (id, tenant_id, label, role, base_url, auth_method,
               encrypted_dek, encrypted_payload, iv, auth_tag,
               created_by_user_id)
            VALUES (:id, :tid, 'Cascade Smoke', 'source',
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
            "sd": "cascade-smoke.test",
            "cred": cred_id,
            "uid": actor,
        },
    )

    run_id = uuid4()
    domain_id = uuid4()
    aa_id = uuid4()
    await db_session.execute(
        text(
            "INSERT INTO preflight_runs (id, tenant_id, mapping_id, status, warnings) "
            "VALUES (:id, :tid, :mid, 'running', '[]'::jsonb)"
        ),
        {"id": run_id, "tid": tid, "mid": mapping_id},
    )
    await db_session.execute(
        text(
            "INSERT INTO preflight_domain (id, tenant_id, preflight_run_id, "
            "source_domain, raw_response) "
            "VALUES (:id, :tid, :rid, 'cascade-smoke.test', '{}'::jsonb)"
        ),
        {"id": domain_id, "tid": tid, "rid": run_id},
    )
    await db_session.execute(
        text(
            "INSERT INTO preflight_auto_attendant "
            "(id, tenant_id, preflight_run_id, preflight_domain_id, "
            "attendant_name, source_user_ext, starting_prompt, raw_response) "
            "VALUES (:id, :tid, :rid, :did, 'Cascade AA', '1000', "
            "'prompt-root', '{}'::jsonb)"
        ),
        {"id": aa_id, "tid": tid, "rid": run_id, "did": domain_id},
    )
    await db_session.flush()

    # ---- Build a 2-node tree: root + child ----
    root = PreflightAutoAttendantMenuNode(
        tenant_id=tid,
        preflight_run_id=run_id,
        preflight_domain_id=domain_id,
        preflight_auto_attendant_id=aa_id,
        parent_auto_attendant_menu_node_id=None,
        parent_option_key=None,
        source_user_ext="1000",
        prompt_id="prompt-root",
        time_frame="*",
        depth=0,
        raw_response={},
    )
    db_session.add(root)
    await db_session.flush()  # populate root.id server-side (also Python-side via default=uuid4)

    child = PreflightAutoAttendantMenuNode(
        tenant_id=tid,
        preflight_run_id=run_id,
        preflight_domain_id=domain_id,
        preflight_auto_attendant_id=aa_id,
        parent_auto_attendant_menu_node_id=root.id,
        parent_option_key="option-1",
        source_user_ext="2000",
        prompt_id="prompt-child",
        time_frame="*",
        depth=1,
        raw_response={},
    )
    db_session.add(child)
    await db_session.flush()

    root_id = root.id
    child_id = child.id

    # Sanity: both rows visible pre-cascade
    pre_count = await db_session.scalar(
        select(PreflightAutoAttendantMenuNode).where(
            PreflightAutoAttendantMenuNode.id.in_([root_id, child_id])
        )
    )
    assert pre_count is not None  # at least one row exists

    # ---- Cascade: delete the parent ----
    await db_session.execute(
        text("DELETE FROM preflight_auto_attendant_menu_node WHERE id = :id"),
        {"id": root_id},
    )
    await db_session.flush()

    # ---- Verify cascade fired ----
    root_after = await db_session.scalar(
        select(PreflightAutoAttendantMenuNode).where(PreflightAutoAttendantMenuNode.id == root_id)
    )
    child_after = await db_session.scalar(
        select(PreflightAutoAttendantMenuNode).where(PreflightAutoAttendantMenuNode.id == child_id)
    )
    assert root_after is None, "root not deleted"
    assert child_after is None, (
        "CASCADE FAILED: child still present after parent delete — "
        "parent_auto_attendant_menu_node_id self-FK ondelete='CASCADE' "
        "regression in migration 016"
    )


# ----- Phase 2-v Cat J: celery_task_id ORM column behavior -----------------


async def test_preflight_run_celery_task_id_column_nullable(db_session):
    """Per Phase 2-v Section 2 §2.2 LOCKED ADD: ``celery_task_id`` is
    VARCHAR(255) NULL on preflight_runs. ORM round-trip:

      1. Insert a PreflightRun WITHOUT celery_task_id → row created,
         column NULL.
      2. UPDATE the row with a task id → re-read returns the value.

    Captures the §2.2 sub-decision "set point: Celery task entry
    sets run.celery_task_id = self.request.id AFTER idempotency
    check, BEFORE pending → running transition" at the schema layer.
    The task body itself lands in Step 5.
    """
    tid = await seed_tenant(db_session, slug=f"celery-task-id-{uuid4().hex[:6]}")
    actor = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)

    # Minimum FK chain for a PreflightRun row.
    cred_id = uuid4()
    await db_session.execute(
        text(
            """
            INSERT INTO platform_credentials
              (id, tenant_id, label, role, base_url, auth_method,
               encrypted_dek, encrypted_payload, iv, auth_tag,
               created_by_user_id)
            VALUES (:id, :tid, 'Cat J Smoke', 'source',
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
            "sd": "cat-j-smoke.test",
            "cred": cred_id,
            "uid": actor,
        },
    )
    await db_session.flush()

    # 1. Insert without celery_task_id (Phase 2-v endpoint creates
    # rows in 'pending' state with celery_task_id NULL).
    run = PreflightRun(
        tenant_id=tid,
        mapping_id=mapping_id,
        status="pending",
        warnings=[],
    )
    db_session.add(run)
    await db_session.flush()

    fetched = await db_session.scalar(select(PreflightRun).where(PreflightRun.id == run.id))
    assert fetched is not None
    assert fetched.celery_task_id is None

    # 2. Task entry would set this at pending → running per §2.2
    # sub-decision. Simulate at the schema layer.
    fetched.celery_task_id = "test-task-id-abc-123"
    await db_session.flush()

    re_read = await db_session.scalar(select(PreflightRun).where(PreflightRun.id == run.id))
    assert re_read is not None
    assert re_read.celery_task_id == "test-task-id-abc-123"


# ----- API-output schema shape (Phase 2-v hotfix) ---------------------------
#
# Migration 019 widened preflight_call_queue_agents.queue_list from int
# to str because an agent assigned to multiple queues comes back from
# NetSapiens as a comma-separated string ('2000,2001'). The API output
# schema (PreflightCallQueueAgentSchema) had stayed int and crashed the
# GET poll with a 500 for any multi-queue agent — surfaced live on
# 1stclasscontractingny.com 2026-05-24. These tests pin the schema to
# str so the next int-narrowing attempt fails fast.


def test_call_queue_agent_schema_accepts_comma_list_queue_list():
    """Multi-queue agent: queue_list comes back as comma-separated str."""
    from app.routers.preflight import PreflightCallQueueAgentSchema

    agent = PreflightCallQueueAgentSchema(
        source_callqueue_ext="2000",
        callqueue_agent_id="sip:201a@example.com",
        login_username="201@example.com",
        queue_list="2000,2001",
    )
    assert agent.queue_list == "2000,2001"


def test_call_queue_agent_schema_accepts_single_str_queue_list():
    """Single-queue agent: still a string ('2001'), not an int — the
    str typing covers both shapes since migration 019."""
    from app.routers.preflight import PreflightCallQueueAgentSchema

    agent = PreflightCallQueueAgentSchema(
        source_callqueue_ext="2001",
        callqueue_agent_id="sip:221a@example.com",
        login_username="221@example.com",
        queue_list="2001",
    )
    assert agent.queue_list == "2001"


def test_call_queue_agent_schema_accepts_null_queue_list():
    """Per-queue endpoint records have no queue_list/queue_list_status."""
    from app.routers.preflight import PreflightCallQueueAgentSchema

    agent = PreflightCallQueueAgentSchema(
        source_callqueue_ext="2000",
        callqueue_agent_id="sip:100a@example.com",
        login_username="100@example.com",
    )
    assert agent.queue_list is None


def test_call_queue_agent_schema_accepts_null_login_username():
    """Offnet entries have no login_username — migration 022 widened
    the DB column to nullable. Output schema must follow or the GET
    poll 500s. Sibling of the queue_list str fix from migration 019."""
    from app.routers.preflight import PreflightCallQueueAgentSchema

    agent = PreflightCallQueueAgentSchema(
        source_callqueue_ext="2001",
        callqueue_agent_id="sip:18005551234@external",
        login_username=None,
    )
    assert agent.login_username is None
