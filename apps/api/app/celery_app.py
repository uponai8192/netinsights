"""Celery application factory. Single source of truth for broker URL,
result backend, task discovery, and global task config.

Per Phase 2-v Section 1 D11: result backend is configured but tasks
declare ``ignore_result=True``. The DB is the source of truth for run
state; the result backend remains wired for Phase 3+ extension.

Per Section 1 D2 (locked option b): task discovery is **explicit** via
the ``include`` list — NOT ``autodiscover_tasks``. Phase 3 adds
``app.tasks.migration`` and extends the include list.

Per Section 1 AQ4 (locked option a): task names are explicit
(``@celery_app.task(name="preflight.start", ...)``) — see
``app/tasks/preflight.py``.

Two worker pools (separate queues so capture concurrency stays
independent of migration concurrency):

    # Default worker — migration tasks
    celery -A app.celery_app worker --concurrency=4 --loglevel=info \
        --queues=celery

    # Capture worker — preflight tasks only
    celery -A app.celery_app worker --concurrency=4 --loglevel=info \
        --queues=capture --hostname=capture@%h

The bulk-capture UI on SourceDomainsPage can enqueue all 600+ domains
at once; routing preflight.start to a dedicated queue means a big batch
caps how many simultaneous source-platform calls fan out, independent
of how many concurrent migrations are running on the default worker.
The per-host token bucket (services.netsapiens.rate_limiter) is still
the aggregate-RPS ceiling — this just controls in-flight count.

Per-mapping concurrency is still blocked at the service layer
(``MigrationAlreadyInProgress`` in services.migration.__init__) — the
worker pool only parallelizes across DIFFERENT mappings.

Test mode: ``tests/conftest.py`` flips ``task_always_eager = True``
via session-scoped autouse fixture per Section 1 D14. Integration
test (Cat G) overrides the flag back to ``False`` for its module
scope per AQ5.
"""

from __future__ import annotations

from celery import Celery

from app.config import settings

celery_app = Celery(
    "ns_migrator",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
    include=["app.tasks.preflight", "app.tasks.migration"],
)

celery_app.conf.update(
    task_ignore_result=True,
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    # task_always_eager defaults to False here; tests flip to True
    # in conftest.py per Section 1 D14.
    task_always_eager=False,
    # Default queue is "celery" (the Celery convention). Capture-style
    # work (preflight.start) is routed to a dedicated "capture" queue
    # so a second worker container can drain it with an independent
    # --concurrency cap — see docstring above. Routes match on task
    # name prefix; everything else falls through to the default.
    task_default_queue="celery",
    task_routes={
        "preflight.start": {"queue": "capture"},
    },
)
