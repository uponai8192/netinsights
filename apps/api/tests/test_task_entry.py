"""Phase 2-v Category B — task entry decorator tests.

Three synchronous tests verify ``start_preflight_task``'s decorator
attributes per Section 1 D2 / D11 / AQ4 + Section 2 §2.2 + Section 3
§3.2:

  - Explicit task name ``"preflight.start"`` (AQ4 (a) lock).
  - ``bind=True`` so the body can read ``self.request.id`` for the
    Section 2 §2.2 worker-side ``celery_task_id`` write.
  - ``ignore_result=True`` per D11 (DB is source of truth).

Pure decorator-shape introspection. Tests do NOT invoke the task
body — Step 3 ships a STUB that raises NotImplementedError; Step 5
lands the real ``_run_preflight`` body. Cat C tests in Step 5
exercise the body.

Placement separate from ``test_celery_app.py`` (Cat A): Cat A tests
the Celery app object; Cat B tests one specific task module. Phase
3's ``migration.commit`` task will extend this file with parallel
test patterns.
"""

from __future__ import annotations

import inspect

from app.tasks.preflight import start_preflight_task


def test_task_entry_name_is_preflight_start():
    """AQ4 (a) lock: explicit task name via ``name=`` kwarg. Short,
    stable across module-location refactors, easy to reference in
    routing / monitoring / queue inspection.
    """
    assert start_preflight_task.name == "preflight.start"


def test_task_entry_bind_true_for_self_request():
    """Section 2 §2.2 worker-side set-point requires the task body
    to read ``self.request.id`` for the ``celery_task_id`` write.
    The ``bind=True`` decorator argument makes Celery pass the task
    instance as the first positional ``self`` argument.

    Celery exposes ``bind=True`` by making the underlying function
    require ``self`` as its first parameter. Inspect the unbound
    function via ``.run.__func__`` and assert.
    """
    underlying = start_preflight_task.run.__func__
    params = list(inspect.signature(underlying).parameters.keys())
    assert params, "task body has no parameters; bind=True should add self"
    assert params[0] == "self", (
        f"bind=True regression: first parameter is {params[0]!r}, expected 'self'. "
        f"Without bind=True the task cannot read self.request.id for "
        f"celery_task_id correlation per Section 2 §2.2."
    )


def test_task_entry_ignore_result_true():
    """D11 lock: ``task_ignore_result=True`` per-task. Reinforces the
    global ``task_ignore_result=True`` in celery_app.py — the
    DB is the source of truth for run state; result backend is
    configured but unused in Phase 2-v.
    """
    assert start_preflight_task.ignore_result is True
