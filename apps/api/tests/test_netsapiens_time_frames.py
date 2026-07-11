"""Tests for NetSapiensClient.list_time_frames + TimeFrame discriminated union.

Phase 2-ii.5 rebuild. TimeFrame is a discriminated union over
``timeframe-type``:

  - ``TimeFrameAlways``      sparse list-record, no nested data
  - ``TimeFrameDaysOfWeek``  nested ``timeframe-days-of-week-array``

Coverage focuses on:
  - The discriminator dispatches correctly to each variant
  - Missing or unknown discriminator values fail loudly with a
    clear validation error
  - The days-of-week variant captures all 28 day-time-pair fields,
    the 8 recurrence-* fields, and the underscored ``end_on`` field
  - Mixed-types responses (1 list, multiple variants) parse cleanly
  - Standard list-endpoint contract: URL params, envelope shape,
    pagination, empty list

Fixtures are real probe data from ``probe_recon/probes/``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

import fakeredis.aioredis
import httpx
import pytest
from pydantic import TypeAdapter, ValidationError

from app.engine.netsapiens import auth as ns_auth
from app.engine.netsapiens.client import NetSapiensClient
from app.engine.netsapiens.errors import NetSapiensInvalidResponse
from app.engine.netsapiens.models import (
    TimeFrame,
    TimeFrameAlways,
    TimeFrameDaysOfWeek,
    TimeFrameSpecificDates,
)
from tests.netsapiens_test_helpers import (
    error_response,
    json_response,
    load_fixture,
    make_mock_transport,
)


@dataclass
class _FakeCredential:
    id: object = "00000000-0000-0000-0000-000000000001"
    base_url: str = "https://portal.example.com/ns-api/v2"
    auth_method: str = "oauth2_password_grant"
    encrypted_dek: bytes = b""
    encrypted_payload: bytes = b""
    iv: bytes = b""
    auth_tag: bytes = b""


_VALID_PAYLOAD = {
    "client_id": "cid",
    "client_secret": "csec",
    "username": "u",
    "password": "p",
}


@pytest.fixture
async def redis_client():
    r = fakeredis.aioredis.FakeRedis(decode_responses=True)
    try:
        yield r
    finally:
        await r.aclose()


def _patch_decrypt(monkeypatch: pytest.MonkeyPatch, payload: dict = _VALID_PAYLOAD) -> None:
    def fake_decrypt(_encrypted) -> bytes:
        return json.dumps(payload).encode("utf-8")

    monkeypatch.setattr(ns_auth, "decrypt_credential", fake_decrypt)


def _client_with_handler(redis, handler) -> NetSapiensClient:
    transport, _ = make_mock_transport(handler)
    return NetSapiensClient(_FakeCredential(), redis, transport=transport)


# TypeAdapter for the discriminated union — same pattern the client uses.
_TF_ADAPTER: TypeAdapter[TimeFrame] = TypeAdapter(TimeFrame)


# ----- discriminator dispatch ------------------------------------------------


def test_time_frame_dispatches_to_always_variant():
    """timeframe-type='always' → TimeFrameAlways (sparse, no nested data)."""
    record = {
        "user": "*",
        "domain": "claude.com.mv",
        "timeframe-id": "2e46e8fdb59e9d47a7c8aa1cb2d82a43",
        "timeframe-name": "Holiday",
        "timeframe-type": "always",
    }
    tf = _TF_ADAPTER.validate_python(record)
    assert isinstance(tf, TimeFrameAlways)
    assert tf.timeframe_type == "always"
    assert tf.timeframe_name == "Holiday"
    assert tf.timeframe_id == "2e46e8fdb59e9d47a7c8aa1cb2d82a43"
    assert tf.user == "*"
    assert tf.domain == "claude.com.mv"


def test_time_frame_dispatches_to_days_of_week_variant():
    """timeframe-type='days-of-week' → TimeFrameDaysOfWeek with nested array."""
    body = load_fixture("timeframes_claude_com_mv.json")
    business_record = next(r for r in body if r["timeframe-name"] == "Business Hours")
    tf = _TF_ADAPTER.validate_python(business_record)
    assert isinstance(tf, TimeFrameDaysOfWeek)
    assert tf.timeframe_type == "days-of-week"
    assert tf.timeframe_name == "Business Hours"
    assert tf.end_on == ""  # underscored field, present on this variant only
    assert len(tf.timeframe_days_of_week_array) == 1


def test_time_frame_specific_dates_preserves_int_end_on_in_raw():
    """Live-surfaced on fontainmechanical.com.mv 2026-05-26:
    NetSapiens emits ``end_on`` as an INT (YYYYMMDD, e.g.,
    20260102) on date-anchored specific-dates frames. The variant's
    extra='allow' config preserves the raw int in .raw; the
    capture's _time_frame_to_row coerces to str at the DB boundary
    (the ORM column is VARCHAR — sending int 4xxs on asyncpg)."""
    record = {
        "user": "*",
        "domain": "fontainmechanical.com.mv",
        "timeframe-id": "4a8582811d0050641677055b63f3077c",
        "timeframe-name": "Early Close",
        "timeframe-type": "specific-dates",
        "end_on": 20260102,
    }
    tf = _TF_ADAPTER.validate_python(record)
    assert isinstance(tf, TimeFrameSpecificDates)
    # int survives in raw (lossless capture)
    assert tf.raw["end_on"] == 20260102


def test_time_frame_dispatches_to_specific_dates_variant():
    """Live-surfaced on fontainmechanical.com.mv 2026-05-26:
    NetSapiens emits ``timeframe-type='specific-dates'`` for
    date-range / recurring-rule schedules. The variant parses
    successfully (extra fields are preserved per model_config
    extra='allow' for losslessness via raw_response)."""
    record = {
        "user": "*",
        "domain": "fontainmechanical.com.mv",
        "timeframe-id": "abc123",
        "timeframe-name": "Holidays",
        "timeframe-type": "specific-dates",
        "timeframe-recurrence-rrule": None,
        "timeframe-expiry-datetime": None,
    }
    tf = _TF_ADAPTER.validate_python(record)
    assert isinstance(tf, TimeFrameSpecificDates)
    assert tf.timeframe_type == "specific-dates"
    assert tf.timeframe_name == "Holidays"
    assert tf.user == "*"
    # Unknown fields survive in .raw (per _NSModel _capture_raw)
    # so the migration writer can consume them later when the
    # full schema lands.
    assert tf.raw["timeframe-recurrence-rrule"] is None


def test_time_frame_dispatch_fails_when_timeframe_type_missing():
    """Pydantic v2 discriminator must be present; missing → ValidationError."""
    record = {
        "user": "*",
        "domain": "claude.com.mv",
        "timeframe-name": "NoType",
        # no timeframe-type
    }
    with pytest.raises(ValidationError) as ei:
        _TF_ADAPTER.validate_python(record)
    # The error message must surface the discriminator problem so future
    # readers can diagnose without consulting Pydantic internals.
    assert "timeframe" in str(ei.value).lower()


def test_time_frame_dispatch_fails_on_unknown_timeframe_type():
    """An unknown timeframe-type value (e.g., the obsolete 'recurring')
    must fail loudly rather than fall through to one of the registered
    variants — protects against silent shape drift on new customer data.
    """
    record = {
        "user": "*",
        "domain": "claude.com.mv",
        "timeframe-name": "Drift",
        "timeframe-type": "recurring",  # invented; not a real variant
    }
    with pytest.raises(ValidationError) as ei:
        _TF_ADAPTER.validate_python(record)
    msg = str(ei.value).lower()
    assert "recurring" in msg or "discriminator" in msg or "timeframe-type" in msg


# ----- days-of-week content coverage -----------------------------------------


def test_days_of_week_entry_captures_all_28_day_time_pairs_from_probe():
    """abcrefrigeration.com Night fixture exercises every day-time-pair
    field including the secondary windows (begin-2/end-2).
    """
    body = load_fixture("timeframes_abcrefrigeration_com.json")
    night = _TF_ADAPTER.validate_python(body[0])
    assert isinstance(night, TimeFrameDaysOfWeek)
    entry = night.timeframe_days_of_week_array[0]

    # Sunday: full 24h with no secondary window
    assert entry.timeframe_weekly_sunday_begin_time_1 == "0000"
    assert entry.timeframe_weekly_sunday_end_time_1 == "2359"
    assert entry.timeframe_weekly_sunday_begin_time_2 == ""
    assert entry.timeframe_weekly_sunday_end_time_2 == ""

    # Monday: TWO windows (00:00-08:00 and 16:30-23:59), exercising the
    # secondary begin-2/end-2 columns.
    assert entry.timeframe_weekly_monday_begin_time_1 == "0000"
    assert entry.timeframe_weekly_monday_end_time_1 == "0800"
    assert entry.timeframe_weekly_monday_begin_time_2 == "1630"
    assert entry.timeframe_weekly_monday_end_time_2 == "2359"

    # Tue/Wed/Thu/Fri follow the same two-window pattern.
    for day in ("tuesday", "wednesday", "thursday", "friday"):
        assert getattr(entry, f"timeframe_weekly_{day}_begin_time_1") == "0000"
        assert getattr(entry, f"timeframe_weekly_{day}_end_time_1") == "0800"
        assert getattr(entry, f"timeframe_weekly_{day}_begin_time_2") == "1630"
        assert getattr(entry, f"timeframe_weekly_{day}_end_time_2") == "2359"

    # Saturday matches Sunday: full 24h, no secondary window.
    assert entry.timeframe_weekly_saturday_begin_time_1 == "0000"
    assert entry.timeframe_weekly_saturday_end_time_1 == "2359"
    assert entry.timeframe_weekly_saturday_begin_time_2 == ""
    assert entry.timeframe_weekly_saturday_end_time_2 == ""


def test_days_of_week_entry_captures_recurrence_fields_verbatim():
    body = load_fixture("timeframes_abcrefrigeration_com.json")
    night = _TF_ADAPTER.validate_python(body[0])
    entry = night.timeframe_days_of_week_array[0]
    assert entry.timeframe_recurrence_begin_date == "20250718"
    assert entry.timeframe_recurrence_type == "weekly"
    assert entry.timeframe_recurrence_custom_interval_count == ""
    assert entry.timeframe_recurrence_custom_interval == ""
    assert entry.timeframe_recurrence_custom_interval_option == ""
    assert entry.timeframe_recurrence_end_option == ""
    assert entry.timeframe_recurrence_end_date == ""
    assert entry.timeframe_expiry_datetime == "2099-01-01T00:00:00+00:00"
    assert entry.timeframe_next_observance_datetime == []


def test_days_of_week_entry_handles_empty_string_secondary_windows():
    """The claude.com.mv Business Hours fixture uses empty-string for
    secondary windows on every day. The model must accept "" without
    coercing it to None or stripping it.
    """
    body = load_fixture("timeframes_claude_com_mv.json")
    business = _TF_ADAPTER.validate_python(
        next(r for r in body if r["timeframe-name"] == "Business Hours")
    )
    entry = business.timeframe_days_of_week_array[0]
    assert entry.timeframe_weekly_monday_begin_time_2 == ""
    assert entry.timeframe_weekly_monday_end_time_2 == ""


def test_days_of_week_parent_accepts_underscored_end_on_field():
    """The ``end_on`` field arrives underscored from the API where every
    sibling is kebab-case (the one anomaly on this entity). Banked in
    HANDOFF.md "Inconsistent casing on a single field."
    """
    body = load_fixture("timeframes_claude_com_mv.json")
    business = _TF_ADAPTER.validate_python(
        next(r for r in body if r["timeframe-name"] == "Business Hours")
    )
    assert business.end_on == ""
    # The raw bag preserves the underscored key verbatim
    assert business.raw["end_on"] == ""


# ----- list_time_frames (mixed-types real-probe response) --------------------


async def test_list_time_frames_parses_mixed_types_from_probe_12(monkeypatch, redis_client):
    """The claude.com.mv list response (real probe 12) has both shapes
    in one response: 2 ``always`` + 1 ``days-of-week``. The client must
    dispatch each to the right variant.
    """
    _patch_decrypt(monkeypatch)
    body = load_fixture("timeframes_claude_com_mv.json")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/timeframes":
            return json_response(body)
        return error_response(500)

    client = _client_with_handler(redis_client, handler)
    frames = await client.list_time_frames("claude.com.mv")

    assert len(frames) == 3
    by_name = {tf.timeframe_name: tf for tf in frames}
    assert isinstance(by_name["Holiday"], TimeFrameAlways)
    assert isinstance(by_name["Lunch"], TimeFrameAlways)
    assert isinstance(by_name["Business Hours"], TimeFrameDaysOfWeek)
    assert len(by_name["Business Hours"].timeframe_days_of_week_array) == 1


async def test_list_time_frames_parses_abcrefrigeration_probe(monkeypatch, redis_client):
    """abcrefrigeration.com probe: 1 days-of-week record, exhaustive
    day-time-pair coverage. Confirms the legacy non-postfix domain
    capture path now works end-to-end.
    """
    _patch_decrypt(monkeypatch)
    body = load_fixture("timeframes_abcrefrigeration_com.json")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == "/ns-api/v2/domains/abcrefrigeration.com/timeframes":
            return json_response(body)
        return error_response(500)

    client = _client_with_handler(redis_client, handler)
    frames = await client.list_time_frames("abcrefrigeration.com")
    assert len(frames) == 1
    night = frames[0]
    assert isinstance(night, TimeFrameDaysOfWeek)
    assert night.timeframe_name == "Night"


# ----- list-endpoint contract (URL params, envelope, pagination) -------------


async def test_list_time_frames_query_string_matches_spec(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)
    captured: dict[str, str] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/timeframes":
            captured.update(dict(req.url.params))
            return json_response([])
        return error_response(500)

    client = _client_with_handler(redis_client, handler)
    await client.list_time_frames("claude.com.mv")

    assert captured["start"] == "0"
    assert captured["limit"] == "100"
    assert "show_all_personal" not in captured


async def test_list_time_frames_envelope_shape_entity_named(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)
    body = load_fixture("timeframes_claude_com_mv.json")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        return json_response({"timeframes": body})

    client = _client_with_handler(redis_client, handler)
    result = await client.list_time_frames("claude.com.mv")
    assert len(result) == 3


async def test_list_time_frames_envelope_shape_generic_data_wrapper(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)
    body = load_fixture("timeframes_claude_com_mv.json")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        return json_response({"data": body})

    client = _client_with_handler(redis_client, handler)
    result = await client.list_time_frames("claude.com.mv")
    assert len(result) == 3


async def test_list_time_frames_unknown_envelope_raises_invalid_response(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        return json_response({"unexpected": "shape"})

    client = _client_with_handler(redis_client, handler)
    with pytest.raises(NetSapiensInvalidResponse):
        await client.list_time_frames("claude.com.mv")


async def test_list_time_frames_empty_list(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        return json_response([])

    client = _client_with_handler(redis_client, handler)
    result = await client.list_time_frames("empty.example.com")
    assert result == []


async def test_list_time_frames_auto_paginates(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)
    one = load_fixture("timeframes_claude_com_mv.json")[0]  # Holiday (always)
    page1 = [dict(one, **{"timeframe-name": f"frame-{i:03d}"}) for i in range(100)]
    page2 = [dict(one, **{"timeframe-name": "final-frame"})]

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/timeframes":
            start = int(req.url.params.get("start", "-1"))
            if start == 0:
                return json_response(page1)
            if start == 100:
                return json_response(page2)
            return json_response([])
        return error_response(500)

    client = _client_with_handler(redis_client, handler)
    result = await client.list_time_frames("claude.com.mv")
    assert len(result) == 101
    assert result[-1].timeframe_name == "final-frame"
