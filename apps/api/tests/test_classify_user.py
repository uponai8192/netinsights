"""Unit tests for classify_user(raw: dict) -> str.

Pure-function dispatcher that normalizes the ``service-code`` field
into one of five variant strings. See HANDOFF.md "classify_user
normalization pattern."
"""

from __future__ import annotations

from app.services.preflight import classify_user


def test_classify_user_empty_string_returns_standard():
    assert classify_user({"service-code": ""}) == "standard"


def test_classify_user_none_returns_standard():
    """Missing key (raw.get returns None) → standard variant."""
    assert classify_user({}) == "standard"


def test_classify_user_whitespace_returns_standard():
    """All-whitespace value strips to '' → standard."""
    assert classify_user({"service-code": "   "}) == "standard"


def test_classify_user_leading_whitespace_normalized():
    """Leading/trailing whitespace strips before dispatch."""
    assert classify_user({"service-code": "  system-aa  "}) == "auto_attendant"


def test_classify_user_system_aa_returns_auto_attendant():
    assert classify_user({"service-code": "system-aa"}) == "auto_attendant"


def test_classify_user_system_queue_returns_queue_or_park():
    assert classify_user({"service-code": "system-queue"}) == "queue_or_park"


def test_classify_user_system_tod_returns_time_of_day():
    assert classify_user({"service-code": "system-tod"}) == "time_of_day"


def test_classify_user_unknown_value_returns_unknown():
    """Defensive escape hatch — preserves variant for warning emission."""
    assert classify_user({"service-code": "system-attendant"}) == "unknown"
    assert classify_user({"service-code": "agent"}) == "unknown"
    assert classify_user({"service-code": "future-thing"}) == "unknown"
