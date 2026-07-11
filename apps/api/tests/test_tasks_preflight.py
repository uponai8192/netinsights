"""Phase 2-v Step 5 — `_run_preflight` async body tests.

Category C (12 collected) + Category H (3) + Category I (3) = 18 tests.

Categories per Section 5 §5.1 LOCKED:
  - Cat C: ``_run_preflight`` algorithm body (idempotency guard,
    state transitions, separate-session failed-state write,
    re-raise after failure, exception-class dispatch parametrize).
  - Cat H: idempotency-skip dispatch for 3 non-pending statuses.
  - Cat I: tenant ContextVar propagation across sync→async boundary.

Test infrastructure (Section 5 §5.4):
  - Real DB via the ``task_db`` fixture. ``async_session_factory``
    in ``app.tasks.preflight`` is monkey-patched to a factory bound
    to the test's engine connection with savepoint-nested sessions.
    All commits inside ``_run_preflight`` become savepoint releases;
    outer transaction rolls back at teardown.
  - ``preflight_service.start_run`` is monkey-patched per-test
    (Section 5 §5.1 Cat C: "Mock start_run").
  - ``get_redis`` is monkey-patched to a sentinel (start_run is
    mocked so the real Redis client is never used).
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.tenant_context import current_tenant_id_var
from app.engine.netsapiens import NetSapiensError
from app.models.preflight_run import PreflightRun
from app.tasks.preflight import _run_preflight, start_preflight_task
from tests.helpers import seed_admin_user, seed_tenant

# ===== Harness =============================================================


@pytest.fixture
async def task_db(engine, monkeypatch):
    """Provides a seeding session for Cat C/H/I tests.

    The patched factory binds to the test connection via savepoint
    nesting. Both the seeding session yielded by this fixture and
    the sessions opened inside ``_run_preflight`` (via the patched
    ``async_session_factory``) share the connection — commits
    become savepoint releases; outer transaction rolls back at
    teardown.
    """
    async with engine.connect() as conn:
        trans = await conn.begin()
        factory = async_sessionmaker(
            bind=conn,
            expire_on_commit=False,
            class_=AsyncSession,
            join_transaction_mode="create_savepoint",
        )
        monkeypatch.setattr("app.tasks.preflight.async_session_factory", factory)
        # Stub out get_redis — start_run is mocked, so the real
        # Redis client is never used. Any sentinel suffices.
        monkeypatch.setattr(
            "app.tasks.preflight.get_redis",
            lambda: SimpleNamespace(name="fake-redis"),
        )
        async with factory() as session:
            try:
                yield session
            finally:
                pass
        await trans.rollback()


def _fresh_session():
    """Open a fresh session bound to the test connection.

    Re-reads the patched ``async_session_factory`` from
    ``app.tasks.preflight`` so tests see the same connection +
    savepoint nesting as ``_run_preflight``'s sessions do.
    """
    from app.tasks import preflight as _t

    return _t.async_session_factory()


async def _seed_pending_run(session: AsyncSession, *, tenant_slug: str) -> tuple[UUID, UUID]:
    """Seed tenant + admin + credential + mapping + PreflightRun(status='pending').

    Returns ``(tenant_id, run_id)``.
    """
    tid = await seed_tenant(session, slug=tenant_slug)
    actor = await seed_admin_user(session)
    current_tenant_id_var.set(tid)

    cred_id = uuid4()
    await session.execute(
        text(
            """
            INSERT INTO platform_credentials
              (id, tenant_id, label, role, base_url, auth_method,
               encrypted_dek, encrypted_payload, iv, auth_tag,
               created_by_user_id)
            VALUES (:id, :tid, 'Cat C/H/I Smoke', 'source',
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
    await session.execute(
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
            "sd": f"{tenant_slug}.test",
            "cred": cred_id,
            "uid": actor,
        },
    )
    run = PreflightRun(
        tenant_id=tid,
        mapping_id=mapping_id,
        status="pending",
        warnings=[],
    )
    session.add(run)
    await session.flush()
    return tid, run.id


def _make_start_run_success_mock(monkeypatch, captured: list) -> None:
    """Patch preflight_service.start_run with a success-path mock.

    Records the call args/kwargs into ``captured`` for assertion;
    updates the run row to completed at success (mimicking real
    start_run's terminal-state behavior at lines 2328-2330 of
    services/preflight.py).
    """

    async def fake(session, redis, *, mapping_id, run):
        captured.append(
            {
                "mapping_id": mapping_id,
                "run_id": run.id,
                "run_status_at_call": run.status,
                "celery_task_id_at_call": run.celery_task_id,
                "tenant_in_ctx": current_tenant_id_var.get(),
            }
        )
        run.status = "completed"
        run.completed_at = datetime.now(UTC)
        await session.flush()

    monkeypatch.setattr("app.services.preflight.start_run", fake)


def _make_start_run_failure_mock(monkeypatch, exc: Exception) -> None:
    """Patch preflight_service.start_run to raise ``exc``."""

    async def fake(session, redis, *, mapping_id, run):
        raise exc

    monkeypatch.setattr("app.services.preflight.start_run", fake)


# ===== Cat C: _run_preflight body (12 collected) ===========================


async def test_run_preflight_calls_start_run_on_pending(task_db, monkeypatch):
    """On a pending run, _run_preflight calls start_run with the
    captured row + correct mapping_id."""
    _tid, run_id = await _seed_pending_run(task_db, tenant_slug=f"c1-{uuid4().hex[:6]}")
    await task_db.commit()

    captured: list[dict[str, Any]] = []
    _make_start_run_success_mock(monkeypatch, captured)

    await _run_preflight(celery_task_id="task-c1", run_id=run_id)

    assert len(captured) == 1
    call = captured[0]
    assert call["run_id"] == run_id
    # status was "running" at the start_run call (set by _run_preflight
    # at the pending→running transition before the start_run call).
    assert call["run_status_at_call"] == "running"


async def test_run_preflight_sets_celery_task_id_at_pending_to_running(task_db, monkeypatch):
    """Section 2 §2.2 worker-side set-point: celery_task_id is set
    AFTER the idempotency check, BEFORE the pending → running
    transition. Verified via the mock's captured state at start_run
    call time.
    """
    _tid, run_id = await _seed_pending_run(task_db, tenant_slug=f"c2-{uuid4().hex[:6]}")
    await task_db.commit()

    captured: list[dict[str, Any]] = []
    _make_start_run_success_mock(monkeypatch, captured)

    await _run_preflight(celery_task_id="task-c2-abc", run_id=run_id)

    assert captured[0]["celery_task_id_at_call"] == "task-c2-abc"


async def test_run_preflight_transitions_pending_to_running_and_commits(task_db, monkeypatch):
    """Before start_run is called, _run_preflight commits the
    pending → running transition + celery_task_id write. A fresh
    session sees the running state during start_run execution.
    """
    _tid, run_id = await _seed_pending_run(task_db, tenant_slug=f"c3-{uuid4().hex[:6]}")
    await task_db.commit()

    async def fake_start_run(s, r, *, mapping_id, run):
        # When start_run is called, the pending→running commit has
        # already happened. Open a FRESH session and verify visibility.
        async with _fresh_session() as fresh:
            seen = await fresh.get(PreflightRun, run_id)
            assert seen is not None
            assert seen.status == "running"
            assert seen.celery_task_id == "task-c3"
        run.status = "completed"
        run.completed_at = datetime.now(UTC)
        await s.flush()

    monkeypatch.setattr("app.services.preflight.start_run", fake_start_run)

    await _run_preflight(celery_task_id="task-c3", run_id=run_id)


async def test_run_preflight_commits_session_on_success(task_db, monkeypatch):
    """On success, the final state (completed + completed_at) is
    persisted via session.commit() after start_run returns.
    """
    _tid, run_id = await _seed_pending_run(task_db, tenant_slug=f"c4-{uuid4().hex[:6]}")
    await task_db.commit()

    captured: list[dict[str, Any]] = []
    _make_start_run_success_mock(monkeypatch, captured)

    await _run_preflight(celery_task_id="task-c4", run_id=run_id)

    # Re-read via fresh session: completed state persisted.
    async with _fresh_session() as fresh:
        seen = await fresh.get(PreflightRun, run_id)
        assert seen is not None
        assert seen.status == "completed"
        assert seen.completed_at is not None


async def test_run_preflight_uses_separate_session_for_failed_write(task_db, monkeypatch):
    """D5 SHAPE: on exception, the FIRST session is rolled back; a
    SEPARATE session is opened to write the failed terminal state.
    Verified by counting factory() invocations.
    """
    _tid, run_id = await _seed_pending_run(task_db, tenant_slug=f"c5-{uuid4().hex[:6]}")
    await task_db.commit()

    from app.tasks import preflight as _t

    original_factory = _t.async_session_factory
    factory_call_count = 0

    def counting_factory(*args, **kwargs):
        nonlocal factory_call_count
        factory_call_count += 1
        return original_factory(*args, **kwargs)

    monkeypatch.setattr("app.tasks.preflight.async_session_factory", counting_factory)
    _make_start_run_failure_mock(monkeypatch, RuntimeError("boom"))

    with pytest.raises(RuntimeError, match="boom"):
        await _run_preflight(celery_task_id="task-c5", run_id=run_id)

    # 2 sessions opened: primary work + separate failed-state write.
    assert factory_call_count == 2


async def test_run_preflight_error_message_captures_exception_format(task_db, monkeypatch):
    """D10 + §3.3 failed-state write: error_message is formatted as
    "{ExceptionClass.__name__}: {str(exc)[:1000]}".
    """
    _tid, run_id = await _seed_pending_run(task_db, tenant_slug=f"c6-{uuid4().hex[:6]}")
    await task_db.commit()

    _make_start_run_failure_mock(monkeypatch, ValueError("snapshot of badness"))

    with pytest.raises(ValueError):
        await _run_preflight(celery_task_id="task-c6", run_id=run_id)

    async with _fresh_session() as fresh:
        seen = await fresh.get(PreflightRun, run_id)
        assert seen is not None
        assert seen.status == "failed"
        assert seen.error_message == "ValueError: snapshot of badness"


async def test_run_preflight_re_raises_after_failed_write(task_db, monkeypatch):
    """D10: after writing the failed-state row, the exception is
    re-raised so Celery worker logs the traceback.
    """
    _tid, run_id = await _seed_pending_run(task_db, tenant_slug=f"c7-{uuid4().hex[:6]}")
    await task_db.commit()

    _make_start_run_failure_mock(monkeypatch, RuntimeError("re-raise me"))

    with pytest.raises(RuntimeError, match="re-raise me"):
        await _run_preflight(celery_task_id="task-c7", run_id=run_id)


async def test_run_preflight_completed_at_set_on_failed_path(task_db, monkeypatch):
    """§3.3: the failed-state write populates completed_at — the
    run completed its lifecycle even though the outcome is failure.
    """
    _tid, run_id = await _seed_pending_run(task_db, tenant_slug=f"c8-{uuid4().hex[:6]}")
    await task_db.commit()

    _make_start_run_failure_mock(monkeypatch, RuntimeError("timestamp it"))

    before = datetime.now(UTC)
    with pytest.raises(RuntimeError):
        await _run_preflight(celery_task_id="task-c8", run_id=run_id)
    after = datetime.now(UTC)

    async with _fresh_session() as fresh:
        seen = await fresh.get(PreflightRun, run_id)
        assert seen is not None
        assert seen.completed_at is not None
        assert before <= seen.completed_at <= after


async def test_run_preflight_skips_when_run_row_missing(task_db, monkeypatch):
    """§3.5: if session.get returns None (missing OR cross-tenant),
    _run_preflight returns early without invoking start_run.
    """
    tid = await seed_tenant(task_db, slug=f"c9-{uuid4().hex[:6]}")
    current_tenant_id_var.set(tid)
    await task_db.commit()

    nonexistent_run_id = uuid4()

    captured: list[dict[str, Any]] = []
    _make_start_run_success_mock(monkeypatch, captured)

    # No exception; just returns.
    await _run_preflight(celery_task_id="task-c9", run_id=nonexistent_run_id)

    # start_run never invoked.
    assert captured == []


# ===== Cat C parametrize (§5.2.1): exception-class dispatch (3 ids) ========


@pytest.mark.parametrize(
    ("exc_class", "exc_args", "expected_class_name"),
    [
        (NetSapiensError, ("simulated 502",), "NetSapiensError"),
        (
            IntegrityError,
            ("stmt", {}, Exception("orig")),
            "IntegrityError",
        ),
        (RuntimeError, ("simulated generic",), "RuntimeError"),
    ],
    ids=["netsapiens-error", "sqlalchemy-error", "generic-exception"],
)
async def test_run_preflight_marks_failed_on_exception_class(
    task_db, monkeypatch, exc_class, exc_args, expected_class_name
):
    """§5.2.1 parametrize: any exception class escaping start_run
    results in status='failed' + error_message populated with the
    exception class name + completed_at set. Catches the D10
    broad-except contract for NetSapiensError + SQLAlchemyError +
    arbitrary Exception subclasses.
    """
    _tid, run_id = await _seed_pending_run(task_db, tenant_slug=f"parm-{uuid4().hex[:6]}")
    await task_db.commit()

    _make_start_run_failure_mock(monkeypatch, exc_class(*exc_args))

    with pytest.raises(exc_class):
        await _run_preflight(celery_task_id="task-parm", run_id=run_id)

    async with _fresh_session() as fresh:
        seen = await fresh.get(PreflightRun, run_id)
        assert seen is not None
        assert seen.status == "failed"
        assert seen.error_message is not None
        assert seen.error_message.startswith(f"{expected_class_name}: ")
        assert seen.completed_at is not None


# ===== Cat H: idempotency-skip dispatch (3 named) ==========================


async def test_idempotency_skips_when_status_already_running(task_db, monkeypatch):
    """§3.5 idempotency: status='running' (broker redelivery while
    worker is mid-task) skips the body. start_run NOT invoked.
    """
    _tid, run_id = await _seed_pending_run(task_db, tenant_slug=f"h1-{uuid4().hex[:6]}")
    # Pre-flip to running (simulates redelivery while worker is busy).
    run = await task_db.get(PreflightRun, run_id)
    run.status = "running"
    run.celery_task_id = "prior-task-id"
    await task_db.commit()

    captured: list[dict[str, Any]] = []
    _make_start_run_success_mock(monkeypatch, captured)

    await _run_preflight(celery_task_id="redelivered-task", run_id=run_id)

    assert captured == []
    # No state mutation either: celery_task_id remains the prior value.
    async with _fresh_session() as fresh:
        seen = await fresh.get(PreflightRun, run_id)
        assert seen.celery_task_id == "prior-task-id"
        assert seen.status == "running"


async def test_idempotency_skips_when_status_completed(task_db, monkeypatch):
    """§3.5 idempotency: status='completed' (broker redelivery after
    successful run) skips the body. start_run NOT invoked.
    """
    _tid, run_id = await _seed_pending_run(task_db, tenant_slug=f"h2-{uuid4().hex[:6]}")
    run = await task_db.get(PreflightRun, run_id)
    run.status = "completed"
    run.celery_task_id = "original-task"
    run.completed_at = datetime.now(UTC)
    await task_db.commit()

    captured: list[dict[str, Any]] = []
    _make_start_run_success_mock(monkeypatch, captured)

    await _run_preflight(celery_task_id="redelivered", run_id=run_id)

    assert captured == []
    async with _fresh_session() as fresh:
        seen = await fresh.get(PreflightRun, run_id)
        assert seen.status == "completed"
        assert seen.celery_task_id == "original-task"


async def test_idempotency_skips_when_status_failed(task_db, monkeypatch):
    """§3.5 idempotency: status='failed' (broker redelivery after
    failure) skips the body. start_run NOT invoked; user manually
    retries by POSTing a new run per D10.
    """
    _tid, run_id = await _seed_pending_run(task_db, tenant_slug=f"h3-{uuid4().hex[:6]}")
    run = await task_db.get(PreflightRun, run_id)
    run.status = "failed"
    run.celery_task_id = "original-task"
    run.error_message = "RuntimeError: original failure"
    run.completed_at = datetime.now(UTC)
    await task_db.commit()

    captured: list[dict[str, Any]] = []
    _make_start_run_success_mock(monkeypatch, captured)

    await _run_preflight(celery_task_id="redelivered", run_id=run_id)

    assert captured == []
    async with _fresh_session() as fresh:
        seen = await fresh.get(PreflightRun, run_id)
        assert seen.status == "failed"
        assert seen.error_message == "RuntimeError: original failure"


# ===== Cat I: tenant ContextVar propagation (3 named) ======================


async def test_tenant_context_propagates_into_async_task_body(task_db, monkeypatch):
    """Section 1 D4 + §3.4: the tenant ContextVar set by the sync
    wrapper propagates into ``_run_preflight``. The mocked
    ``start_run`` captures ``current_tenant_id_var.get()`` at call
    time; assert it matches the tenant set by the test.
    """
    tid, run_id = await _seed_pending_run(task_db, tenant_slug=f"i1-{uuid4().hex[:6]}")
    await task_db.commit()

    captured: list[dict[str, Any]] = []
    _make_start_run_success_mock(monkeypatch, captured)

    # Mimic the sync wrapper's set: tenant ContextVar is already set
    # via _seed_pending_run; verify the mock sees it.
    await _run_preflight(celery_task_id="task-i1", run_id=run_id)

    assert captured[0]["tenant_in_ctx"] == tid


async def test_tenant_context_set_before_db_query(task_db, monkeypatch):
    """§3.5: the session.get DB query inside _run_preflight runs
    under the tenant filter. Cross-tenant lookup returns None,
    triggering the early-return path.

    Setup: run row exists in tenant A; ContextVar set to tenant B;
    _run_preflight's session.get returns None (filtered out by
    do_orm_execute); start_run is NEVER called.
    """
    tid_a, run_id = await _seed_pending_run(task_db, tenant_slug=f"i2a-{uuid4().hex[:6]}")
    # Seed a second tenant; switch ContextVar to it.
    tid_b = await seed_tenant(task_db, slug=f"i2b-{uuid4().hex[:6]}")
    await task_db.commit()

    current_tenant_id_var.set(tid_b)

    captured: list[dict[str, Any]] = []
    _make_start_run_success_mock(monkeypatch, captured)

    # _run_preflight runs under tenant B; the run row belongs to
    # tenant A → session.get returns None → early return.
    await _run_preflight(celery_task_id="task-i2", run_id=run_id)

    # start_run never invoked.
    assert captured == []
    # Run row still exists in tenant A (no mutation by _run_preflight).
    current_tenant_id_var.set(tid_a)
    async with _fresh_session() as fresh:
        seen = await fresh.get(PreflightRun, run_id)
        assert seen is not None
        assert seen.status == "pending"  # untouched
        assert seen.celery_task_id is None


def test_tenant_context_reset_after_task_completes(monkeypatch):
    """Section 1 D4 + §3.4: the sync wrapper's try/finally restores
    the tenant ContextVar to its pre-task value after the task
    body returns (whether success or exception).

    Sync test — no DB needed. ``_run_preflight`` mocked to a no-op
    async coroutine. Verifies the try/finally pattern in
    ``start_preflight_task`` matches ``auth/dependencies.py``.
    """

    async def _noop(**kwargs):
        return None

    monkeypatch.setattr("app.tasks.preflight._run_preflight", _noop)

    pre_value = current_tenant_id_var.get()

    tenant_id = uuid4()
    run_id = uuid4()

    # Invoke the sync wrapper via the bound .run() method — Celery
    # binds `self` to the task instance automatically. The real task
    # has a default Context for ``.request`` so ``self.request.id``
    # resolves without an explicit task-execution context.
    start_preflight_task.run(str(run_id), str(tenant_id))

    post_value = current_tenant_id_var.get()
    assert post_value == pre_value, (
        f"ContextVar leak: pre={pre_value!r} post={post_value!r}. "
        f"Sync wrapper's try/finally reset() did not restore the token."
    )


# ----- per-task singleton cleanup helpers ----------------------------------


class _CleanupCounters:
    """Tracks close_redis + engine.dispose call counts. Substituted into
    ``app.tasks.preflight`` via monkeypatch so the cleanup-on-each-task
    contract is observable from the test."""

    def __init__(self) -> None:
        self.close_redis_calls = 0
        self.engine_dispose_calls = 0

    def install(self, monkeypatch) -> None:
        async def fake_close_redis() -> None:
            self.close_redis_calls += 1

        async def fake_dispose() -> None:
            self.engine_dispose_calls += 1

        class _FakeEngine:
            dispose = staticmethod(fake_dispose)

        monkeypatch.setattr("app.tasks.preflight.close_redis", fake_close_redis)
        monkeypatch.setattr("app.tasks.preflight.engine", _FakeEngine())


# ----- per-task singleton cleanup (Celery event-loop hotfix) ---------------
#
# Live-surfaced on Atlantech myvoip 2026-05-25: module-level redis +
# SQLAlchemy engine bind connections to the FIRST asyncio loop that
# touches them. asyncio.run() per Celery task creates a fresh loop +
# tears it down; task N+1 crashes with "Event loop is closed" /
# "attached to a different loop" when it touches the cached singletons.
#
# Fix: _run_preflight's outer try/finally calls close_redis() +
# engine.dispose() while THIS task's loop is still active. These
# tests pin the cleanup-on-each-task contract — both on success and
# failure — so a future "don't bother cleaning up" refactor fails CI.


async def test_run_preflight_disposes_singletons_on_success(task_db, monkeypatch):
    """close_redis + engine.dispose run in the finally even when the
    happy path completes cleanly. Without this, task N+1 in the same
    worker process crashes on stale-loop-bound connections."""
    _tid, run_id = await _seed_pending_run(task_db, tenant_slug=f"clu-{uuid4().hex[:6]}")
    await task_db.commit()

    counters = _CleanupCounters()
    counters.install(monkeypatch)
    _make_start_run_success_mock(monkeypatch, [])

    await _run_preflight(celery_task_id="task-cleanup-ok", run_id=run_id)

    assert counters.close_redis_calls == 1, "close_redis must run in the success path"
    assert counters.engine_dispose_calls == 1, "engine.dispose must run in the success path"


async def test_run_preflight_disposes_singletons_on_failure(task_db, monkeypatch):
    """Same cleanup must run when start_run raises — without it, the
    next task can't open a connection."""
    _tid, run_id = await _seed_pending_run(task_db, tenant_slug=f"clf-{uuid4().hex[:6]}")
    await task_db.commit()

    counters = _CleanupCounters()
    counters.install(monkeypatch)
    _make_start_run_failure_mock(monkeypatch, RuntimeError("boom — cleanup must still run"))

    with pytest.raises(RuntimeError, match="boom — cleanup must still run"):
        await _run_preflight(celery_task_id="task-cleanup-fail", run_id=run_id)

    assert counters.close_redis_calls == 1, "close_redis must run in the failure path"
    assert counters.engine_dispose_calls == 1, "engine.dispose must run in the failure path"


async def test_run_preflight_cleanup_does_not_mask_original_exception(task_db, monkeypatch):
    """If cleanup itself raises (rare but possible — e.g. transport
    flake), the original task exception must still propagate.
    Otherwise an obscure cleanup error replaces the real failure in
    the worker log."""
    _tid, run_id = await _seed_pending_run(task_db, tenant_slug=f"clm-{uuid4().hex[:6]}")
    await task_db.commit()

    async def raising_close_redis() -> None:
        raise OSError("connection reset during aclose")

    async def raising_dispose() -> None:
        raise OSError("pool dispose hit a partition")

    class _RaisingEngine:
        dispose = staticmethod(raising_dispose)

    monkeypatch.setattr("app.tasks.preflight.close_redis", raising_close_redis)
    monkeypatch.setattr("app.tasks.preflight.engine", _RaisingEngine())
    _make_start_run_failure_mock(monkeypatch, ValueError("the real failure"))

    # The original ValueError must surface, NOT the cleanup OSErrors.
    with pytest.raises(ValueError, match="the real failure"):
        await _run_preflight(celery_task_id="task-cleanup-mask", run_id=run_id)
