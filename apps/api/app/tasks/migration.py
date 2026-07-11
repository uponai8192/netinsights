"""Phase 4 portal-Phase-1 migration task: async wrapper around the
existing ``run_migration`` orchestrator chain.

Mirrors ``app/tasks/preflight.py`` shape — sync task body sets tenant
context per ARCHITECTURE.md §12.3, bridges into the async
``_run_migration`` body via ``asyncio.run()``. The async body owns
session lifecycle, idempotency check, state transitions, the
``celery_task_id`` write, and per-task singleton cleanup (close_redis +
engine.dispose) so the next task on the same worker process gets fresh
loop-bound connections.

The orchestrator itself (``services.migration.run_migration``) is
invoked unchanged — the task accepts a pre-created pending row from
the API router and passes it through via the ``migration_run`` kwarg.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from uuid import UUID

from app.cache import close_redis, get_redis
from app.celery_app import celery_app
from app.db.session import async_session_factory, engine
from app.db.tenant_context import current_tenant_id_var
from app.models.migration_run import MigrationRun
from app.services.migration import run_migration

log = logging.getLogger(__name__)


@celery_app.task(name="migration.start", bind=True, ignore_result=True)
def start_migration_task(self, run_id: str, tenant_id: str, dry_run: bool = False) -> None:
    """Celery task entry — sync wrapper for the async migration body.

    Sets the tenant ContextVar in a try/finally matching
    ``auth/dependencies.py:123-127`` verbatim, then bridges into the
    async body via ``asyncio.run()``.

    Args:
        run_id: ``MigrationRun.id`` as a JSON-serializable string
            (Celery payloads must be JSON-compatible per
            ``task_serializer="json"`` in celery_app.py).
        tenant_id: tenant UUID as string.
        dry_run: when True, the orchestrator skips every destination
            write. Default False matches the CLI's commit semantics.

    Returns:
        None — per Section 1 D11 ``task_ignore_result=True``; the DB
        is the source of truth for run state.
    """
    token = current_tenant_id_var.set(UUID(tenant_id))
    try:
        asyncio.run(
            _run_migration(
                celery_task_id=self.request.id,
                run_id=UUID(run_id),
                dry_run=dry_run,
            )
        )
    finally:
        current_tenant_id_var.reset(token)


async def _run_migration(celery_task_id: str, run_id: UUID, dry_run: bool) -> None:
    """Async body — owns session lifecycle + per-task singleton cleanup.

    The cleanup wrapper mirrors ``app/tasks/preflight.py`` to dispose
    the module-level redis client + SA engine pool while this task's
    asyncio loop is still active (Celery's ``asyncio.run()`` per task
    creates a fresh loop and closes it on exit, but the singletons
    survive across tasks in the same worker process — the next task
    would otherwise try to use connections bound to the closed loop).

    Cleanup MUST NOT raise: if it raises during finally while an
    exception is in flight from the try-block, Python masks the
    original exception with the cleanup one. Swallow + log instead.
    """
    redis = get_redis()
    try:
        await _do_run_migration(celery_task_id, run_id, dry_run, redis)
    finally:
        try:
            await close_redis()
        except Exception as cleanup_exc:
            log.warning(
                "migration task cleanup: close_redis failed run_id=%s err=%s",
                run_id,
                cleanup_exc,
            )
        try:
            await engine.dispose()
        except Exception as cleanup_exc:
            log.warning(
                "migration task cleanup: engine.dispose failed run_id=%s err=%s",
                run_id,
                cleanup_exc,
            )


async def _do_run_migration(
    celery_task_id: str, run_id: UUID, dry_run: bool, redis: object
) -> None:
    """Inner body extracted from ``_run_migration`` so the cleanup
    wrapper doesn't re-indent the existing logic.

    Lifecycle:
      1. Load the pending row (tenant filter applied via ContextVar).
      2. Idempotency: skip if status is not "pending" (re-delivery,
         operator already kicked it).
      3. Transition pending → running, write celery_task_id (worker-
         side set-point), commit so the operator's GET poll sees it.
      4. Call the orchestrator with the row passed in via
         ``migration_run`` — the orchestrator owns its own internal
         status transitions on success (completed) / failure (failed).
      5. Commit on success.
      6. On exception: rollback the dirty session, open a SEPARATE
         session to write status="failed" + error_message so the
         operator sees the failure via GET.
    """
    async with async_session_factory() as session:
        run = await session.get(MigrationRun, run_id)
        if run is None:
            log.warning(
                "migration task: run row not found run_id=%s task_id=%s",
                run_id,
                celery_task_id,
            )
            return
        if run.status != "pending":
            log.warning(
                "migration task: idempotency skip run_id=%s status=%s task_id=%s",
                run_id,
                run.status,
                celery_task_id,
            )
            return

        # Capture preflight_run_id + tenant_id before the orchestrator
        # call. The orchestrator transitions status to "running" itself
        # and sets started_at when migration_run.started_at is None
        # (per the run_migration refactor that accompanies this task).
        preflight_run_id = run.preflight_run_id
        tenant_id = run.tenant_id

        # Worker-side set-point so POST /api/migration-runs/{id}/kill
        # can revoke a stuck task by id. Persisted BEFORE the long
        # orchestrator call so the kill route has a target even if the
        # task hangs on its first HTTP write.
        run.celery_task_id = celery_task_id
        await session.commit()

        try:
            await run_migration(
                session,
                redis,
                tenant_id=tenant_id,
                preflight_run_id=preflight_run_id,
                dry_run=dry_run,
                migration_run=run,
            )
            await session.commit()
        except Exception as exc:
            await session.rollback()
            async with async_session_factory() as fresh:
                stale = await fresh.get(MigrationRun, run_id)
                if stale is not None and stale.status in ("pending", "running"):
                    stale.status = "failed"
                    stale.error_message = f"{type(exc).__name__}: {str(exc)[:1000]}"
                    stale.completed_at = datetime.now(UTC)
                    await fresh.commit()
            raise
