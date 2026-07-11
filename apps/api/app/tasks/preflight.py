"""Phase 2-v preflight task: async wrapper around the existing
start_run capture chain.

Sync task body sets tenant context per ARCHITECTURE.md §12.3 + D4,
bridges into the async _run_preflight body via asyncio.run() per D13.
The async body owns session lifecycle, idempotency check, state
transitions, and the celery_task_id write per Section 3 §3.3 LOCKED.

The capture chain itself (preflight_service.start_run) is invoked
unchanged per Q2 thin-Celery-wrapper lock.

Step 5/6/7 sequencing note: this body calls
``preflight_service.start_run(..., run=run)`` per Section 3 §3.3
LOCKED. The ``run=`` kwarg lands on start_run's signature in Step 6
(backward-compat optional kwarg per §3.9). Between Steps 5-6 the
``run=run`` call would TypeError, but the production POST endpoint
doesn't enqueue tasks until Step 7 — nothing reaches this code
path in the intermediate state. Cat C tests mock start_run, so
the test gate also passes without Step 6's signature change.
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
from app.models.preflight_run import PreflightRun
from app.services import preflight as preflight_service

log = logging.getLogger(__name__)


@celery_app.task(name="preflight.start", bind=True, ignore_result=True)
def start_preflight_task(self, run_id: str, tenant_id: str) -> None:
    """Celery task entry per Section 3 §3.2 LOCKED.

    Sync wrapper. Sets the tenant ContextVar in a try/finally
    matching ``auth/dependencies.py:123-127`` verbatim, then
    bridges into the async ``_run_preflight`` body via
    ``asyncio.run()`` per D13.

    Args:
        run_id: ``PreflightRun.id`` as a JSON-serializable string
            (Celery payloads must be JSON-compatible per
            ``task_serializer="json"`` in celery_app.py).
        tenant_id: tenant UUID as string.

    Returns:
        None — per Section 1 D11 ``task_ignore_result=True``;
        DB is the source of truth for run state.
    """
    token = current_tenant_id_var.set(UUID(tenant_id))
    try:
        asyncio.run(
            _run_preflight(
                celery_task_id=self.request.id,
                run_id=UUID(run_id),
            )
        )
    finally:
        current_tenant_id_var.reset(token)


async def _run_preflight(celery_task_id: str, run_id: UUID) -> None:
    """Async body of ``start_preflight_task`` per Section 3 §3.3
    LOCKED.

    Owns (per Section 1 D5 SHAPE):
      - Session lifecycle (open + commit / rollback under
        ``async with``).
      - Idempotency check (D3 + D7 cross-link — §3.5 ordering).
      - State transitions: ``pending → running`` (this body),
        ``running → completed`` / ``running → failed`` (handled by
        ``start_run`` internally; failed-state write uses a
        SEPARATE session per D5 SHAPE when start_run's own catch
        is bypassed by non-NetSapiensError exceptions).
      - ``celery_task_id`` write at task entry (Section 2 §2.2
        worker-side set-point).

    Delegates the capture chain to ``preflight_service.start_run``
    unchanged per Q2 thin-Celery-wrapper lock.

    Per-task singleton cleanup (live-surfaced on Atlantech myvoip
    2026-05-25): module-level ``app.cache._client`` (redis) and
    ``app.db.session.engine`` (SQLAlchemy async engine) bind their
    pooled connections to the FIRST asyncio loop that touches them.
    Celery's ``asyncio.run()`` per task creates a fresh loop and
    closes it on exit — but the singletons survive across tasks in
    the same worker process. Task N+1 then tries to use connections
    bound to task N's now-closed loop and crashes with "Event loop
    is closed" / "attached to a different loop".

    Fix: in the ``finally`` below, close the redis client + dispose
    the SA engine WHILE this task's loop is still active. Cleanup
    happens in the right loop; next task's ``asyncio.run()`` creates
    fresh connections in its own loop. ``close_redis()`` also nils
    the cached client so the next ``get_redis()`` creates fresh;
    ``engine.dispose()`` closes pooled connections so the next
    ``async_session_factory()`` checkout opens fresh ones in the
    then-current loop. The engine + factory objects themselves
    survive (rebind would require updating every importer).

    Cleanup MUST NOT raise: if it raises during finally while an
    exception is in flight from the try-block, Python masks the
    original exception with the cleanup one. Swallow + log instead.
    """
    redis = get_redis()

    try:
        await _do_run_preflight(celery_task_id, run_id, redis)
    finally:
        try:
            await close_redis()
        except Exception as cleanup_exc:
            log.warning(
                "preflight task cleanup: close_redis failed run_id=%s err=%s",
                run_id,
                cleanup_exc,
            )
        try:
            await engine.dispose()
        except Exception as cleanup_exc:
            log.warning(
                "preflight task cleanup: engine.dispose failed run_id=%s err=%s",
                run_id,
                cleanup_exc,
            )


async def _do_run_preflight(celery_task_id: str, run_id: UUID, redis: object) -> None:
    """Inner body extracted from _run_preflight so the outer wrapper
    can add per-task singleton cleanup in a try/finally without
    indenting the existing logic."""
    async with async_session_factory() as session:
        # Idempotency check (D3 + D7 ordering — §3.5). The
        # session.get query runs under the tenant ContextVar set
        # by the sync wrapper; do_orm_execute injects the
        # tenant filter automatically.
        run = await session.get(PreflightRun, run_id)
        if run is None:
            log.warning(
                "preflight task: run row not found run_id=%s task_id=%s",
                run_id,
                celery_task_id,
            )
            return
        if run.status != "pending":
            log.warning(
                "preflight task: idempotency skip run_id=%s status=%s task_id=%s",
                run_id,
                run.status,
                celery_task_id,
            )
            return

        # State transition: pending → running (D7) + celery_task_id
        # worker-side set-point (Section 2 §2.2).
        run.celery_task_id = celery_task_id
        run.status = "running"
        await session.commit()

        try:
            await preflight_service.start_run(
                session,
                redis,
                mapping_id=run.mapping_id,
                run=run,  # backward-compat kwarg added in Step 6
            )
            # start_run sets status="completed" + completed_at +
            # flush at success (existing body). Commit here
            # persists everything (capture rows + final state).
            await session.commit()
        except Exception as exc:
            # First session is dirty — rollback discards any
            # pending writes from start_run so the failed-state
            # write can land cleanly via a separate session.
            await session.rollback()

            # SEPARATE session per D5 SHAPE: the first session's
            # transaction is dead at the exception boundary.
            async with async_session_factory() as fresh:
                stale = await fresh.get(PreflightRun, run_id)
                if stale is not None and stale.status == "running":
                    stale.status = "failed"
                    stale.error_message = f"{type(exc).__name__}: {str(exc)[:1000]}"
                    stale.completed_at = datetime.now(UTC)
                    await fresh.commit()

            # Re-raise so Celery worker logs the traceback per D10.
            raise
