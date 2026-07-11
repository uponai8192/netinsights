"""Phase 2-v Category A — Celery app config tests.

Three synchronous tests verify that the Celery app config wires up
correctly against ``app.config.settings``:

  - Broker URL is read from ``settings.celery_broker_url`` (Section 1 D1).
  - Result backend is read from ``settings.celery_result_backend``
    (still configured per D11 even though tasks declare
    ``ignore_result=True``; reserved for Phase 3+ extension).
  - Task discovery is **explicit** via the ``include`` list (Section
    1 D2 (b) lock — NOT ``autodiscover_tasks``).

No DB, no asyncio, no broker connectivity required. Pure introspection
of the Celery app object.
"""

from __future__ import annotations

from app.celery_app import celery_app
from app.config import settings


def test_celery_app_uses_broker_url_from_settings():
    """D1 lock: broker URL comes from settings.celery_broker_url
    (default redis://localhost:6379/1 per config.py + recon Q4).
    """
    assert celery_app.conf.broker_url == settings.celery_broker_url


def test_celery_app_uses_result_backend_from_settings():
    """D11 lock: result backend wired from settings.celery_result_backend
    even though tasks ignore_result=True. Reserved for Phase 3+ where
    AsyncResult.get() patterns may surface.
    """
    assert celery_app.conf.result_backend == settings.celery_result_backend


def test_celery_app_uses_explicit_include_not_autodiscover():
    """D2 (b) lock: task discovery is explicit via include list, NOT
    autodiscover_tasks. Migration/preflight tasks were removed for
    NetInsights, so the include list is currently empty; this test
    guards against accidental switch to autodiscover.
    """
    assert celery_app.conf.include == []
