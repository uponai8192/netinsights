"""Celery task modules.

Task discovery is EXPLICIT via the ``include`` list on the Celery
app config (see app/celery_app.py). NO autodiscover. New task
modules added to this package MUST also be added to that include
list — keeps the discovery contract greppable per Phase 2-v
Section 1 D2 (b) lock.
"""
