"""Tests for User-related NetSapiens Pydantic models + client methods.

Coverage per Phase 2-iii Section 5.4.1 + 5.4.3:
  - User Pydantic model parses each service-code variant fixture
  - Polymorphic str|int fields paired (caller_id_number, voicemail_greeting_index)
  - AnswerRule preserves all 7 nested sub-objects in raw_response
  - AutoAttendant 5-field discovery shape (read_path captured verbatim)
  - CallQueue list-shape + detail-shape + null callqueue_source_match
  - CallQueueAgent bulk-endpoint queue_list int + per-queue endpoint
  - list-endpoint contract (URL params, envelope shapes, pagination)
"""

from __future__ import annotations

import json
from dataclasses import dataclass

import fakeredis.aioredis
import httpx
import pytest

from app.engine.netsapiens import auth as ns_auth
from app.engine.netsapiens.client import NetSapiensClient
from app.engine.netsapiens.errors import NetSapiensInvalidResponse
from app.engine.netsapiens.models import (
    AnswerRule,
    AutoAttendant,
    CallQueue,
    CallQueueAgent,
    User,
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


def _patch_decrypt(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_decrypt(_encrypted) -> bytes:
        return json.dumps(_VALID_PAYLOAD).encode("utf-8")

    monkeypatch.setattr(ns_auth, "decrypt_credential", fake_decrypt)


def _client(redis, handler) -> NetSapiensClient:
    transport, _ = make_mock_transport(handler)
    return NetSapiensClient(_FakeCredential(), redis, transport=transport)


# ----- User Pydantic model shape coverage ------------------------------------


def test_user_parses_tod_record_from_probe_71():
    """TOD user from claude.com.mv probe — service-code=system-tod."""
    body = load_fixture("users_claude_com_mv.json")
    tod = User.model_validate(body[0])
    assert tod.user == "12124716024"
    assert tod.service_code == "system-tod"
    assert tod.name_first_name == "TOD"
    assert tod.emergency_address_id == "a-6a065b9f6ff0d"
    assert tod.emergency_address_source == "domain_level"


def test_user_parses_real_user_record_from_probe_87():
    """Shawna (real user, service-code='') from abcrefrigeration probe."""
    body = load_fixture("user_detail_shawna.json")
    shawna = User.model_validate(body)
    assert shawna.user == "221"
    assert shawna.service_code == ""
    assert shawna.name_first_name == "Shawna"
    assert shawna.user_scope == "Office Manager"
    # Detail-only field — load-bearing for compliance
    assert shawna.recording_configuration == "no"
    assert shawna.emergency_address_id == "a-62cf3608c379c"


def test_user_parses_aa_record_from_probe_89():
    body = load_fixture("user_detail_aa_abcref.json")
    aa = User.model_validate(body)
    assert aa.user == "2000"
    assert aa.service_code == "system-aa"


def test_user_parses_park_record_from_probe_88():
    body = load_fixture("user_detail_park_abcref.json")
    park = User.model_validate(body)
    assert park.user == "701"
    assert park.service_code == "system-queue"
    assert park.name_last_name == "1"  # "Park 1"


def test_user_accepts_int_caller_id_number():
    """probe 71 + 82: caller-id-number arrives as JSON int."""
    body = load_fixture("users_claude_com_mv.json")
    tod = User.model_validate(body[0])
    assert tod.caller_id_number == 4125551212  # int preserved at Pydantic layer
    assert isinstance(tod.caller_id_number, int)


def test_user_accepts_str_caller_id_number():
    """Paired str case — bank polymorphic shape explicitly."""
    record = {
        "domain": "x",
        "user": "100",
        "login-username": "100@x",
        "caller-id-number": "Anonymous",
    }
    u = User.model_validate(record)
    assert u.caller_id_number == "Anonymous"
    assert isinstance(u.caller_id_number, str)


def test_user_accepts_int_voicemail_greeting_index():
    """probe 87: voicemail-greeting-index = 1 (int)."""
    body = load_fixture("user_detail_shawna.json")
    shawna = User.model_validate(body)
    assert shawna.voicemail_greeting_index == 1
    assert isinstance(shawna.voicemail_greeting_index, int)


def test_user_accepts_empty_string_voicemail_greeting_index():
    """probe 88 (park): voicemail-greeting-index = '' — polymorphic empty case."""
    body = load_fixture("user_detail_park_abcref.json")
    park = User.model_validate(body)
    assert park.voicemail_greeting_index == ""


# ----- AnswerRule shape coverage ---------------------------------------------


def test_answer_rule_parses_probe_123_shape():
    body = load_fixture("user_answer_rules_shawna.json")
    rule = AnswerRule.model_validate(body[0])
    assert rule.domain == "abcrefrigeration.com"
    assert rule.user == "221"
    assert rule.source_time_frame_name == "*"  # benign builtin
    assert rule.ordinal_priority == 99
    assert rule.is_active is True
    assert rule.enabled == "no"


def test_answer_rule_preserves_all_7_nested_sub_objects_in_raw():
    """Load-bearing assertion: the 7 heterogeneous sub-objects must
    survive into raw_response so Phase 3 write engine can read them.
    """
    body = load_fixture("user_answer_rules_shawna.json")
    rule = AnswerRule.model_validate(body[0])
    for sub_key in (
        "call-screening",
        "do-not-disturb",
        "forward-always",
        "forward-no-answer",
        "forward-on-busy",
        "forward-when-unregistered",
        "simultaneous-ring",
    ):
        assert sub_key in rule.raw, f"missing {sub_key} in raw"
        assert isinstance(rule.raw[sub_key], dict)


def test_answer_rule_preserves_mixed_int_str_simultaneous_ring_parameters():
    """probe 123: simultaneous-ring.parameters = ['<OwnDevices>', 221]"""
    body = load_fixture("user_answer_rules_shawna.json")
    rule = AnswerRule.model_validate(body[0])
    params = rule.raw["simultaneous-ring"]["parameters"]
    assert params == ["<OwnDevices>", 221]  # str + int preserved


def test_answer_rule_dispatches_time_frame_alias():
    """The 'time-frame' kebab key maps to source_time_frame_name on the model."""
    body = load_fixture("user_answer_rules_shawna.json")
    rule = AnswerRule.model_validate(body[0])
    assert rule.source_time_frame_name == body[0]["time-frame"]


# ----- AutoAttendant shape coverage ------------------------------------------


def test_auto_attendant_parses_probe_140_shape():
    body = load_fixture("autoattendants_abcrefrigeration_com.json")
    aa = AutoAttendant.model_validate(body[0])
    assert aa.attendant_name == "Auto Attendant"
    assert aa.source_user_ext == "2000"
    assert aa.starting_prompt == "Prompt_200001"


def test_auto_attendant_timeframes_list_preserves_default_sentinel():
    body = load_fixture("autoattendants_abcrefrigeration_com.json")
    aa = AutoAttendant.model_validate(body[0])
    assert aa.timeframes == ["Default"]  # benign builtin


def test_auto_attendant_read_path_captured_verbatim():
    """read_path is the menu-tree endpoint, captured for 2-iii.5 fetch."""
    body = load_fixture("autoattendants_abcrefrigeration_com.json")
    aa = AutoAttendant.model_validate(body[0])
    assert aa.read_path == ("/ns-api/v2/domains/abcrefrigeration.com/attendants/2000/Prompt_200001")


# ----- CallQueue shape coverage ----------------------------------------------


def test_call_queue_parses_list_endpoint_queue_record():
    """probe 128 queue 2001 — Ring All dispatch."""
    body = load_fixture("callqueues_abcrefrigeration_com.json")
    queue = CallQueue.model_validate(body[0])
    assert queue.callqueue == "2001"
    assert queue.description == "Day"
    assert queue.callqueue_dispatch_type == "Ring All"
    assert queue.callqueue_count_agents_total == 6
    assert queue.callqueue_sim_ring_1st_round == 0  # queue-only, preserved
    assert queue.callqueue_sim_ring_increment == 1
    # List-only runtime aggregate
    assert queue.agent_loggedin_count == 6


def test_call_queue_parses_list_endpoint_park_record():
    """probe 128 park 701 — dispatch_type='-'."""
    body = load_fixture("callqueues_abcrefrigeration_com.json")
    park = next(c for c in body if c["callqueue"] == "701")
    p = CallQueue.model_validate(park)
    assert p.callqueue == "701"
    assert p.callqueue_dispatch_type == "-"
    assert p.callqueue_count_agents_total == 0
    # Parks don't have sim-ring fields — NULL after parse
    assert p.callqueue_sim_ring_1st_round is None


def test_call_queue_parses_detail_endpoint_queue_record():
    """probe 129 — detail endpoint includes recording_configuration."""
    body = load_fixture("callqueue_detail_2001.json")
    queue = CallQueue.model_validate(body)
    assert queue.recording_configuration == "no"
    # Runtime aggregates absent on detail endpoint
    assert queue.agent_loggedin_count is None


def test_call_queue_parses_detail_endpoint_park_record():
    """probe 130 — park detail."""
    body = load_fixture("callqueue_detail_701.json")
    park = CallQueue.model_validate(body)
    assert park.recording_configuration == "no"
    assert park.callqueue_dispatch_type == "-"


def test_call_queue_accepts_null_source_match():
    """probe data shows callqueue_source_match = null."""
    body = load_fixture("callqueues_abcrefrigeration_com.json")
    q = CallQueue.model_validate(body[0])
    assert q.callqueue_source_match is None


def test_call_queue_dispatch_type_preserved_verbatim():
    """No enum coercion — values captured exactly as the API returns them."""
    body = load_fixture("callqueues_abcrefrigeration_com.json")
    types = [CallQueue.model_validate(c).callqueue_dispatch_type for c in body]
    assert types == ["Ring All", "-", "-", "-"]


# ----- CallQueueAgent shape coverage -----------------------------------------


def test_call_queue_agent_parses_bulk_endpoint_record():
    body = load_fixture("agents_bulk_abcrefrigeration_com.json")
    agent = CallQueueAgent.model_validate(body[0])
    assert agent.callqueue == "2001"
    assert agent.callqueue_agent_id == "sip:221a@abcrefrigeration.com"
    assert agent.login_username == "221@abcrefrigeration.com"
    assert agent.name_full_name == "Shawna Driesbach"
    assert agent.callqueue_agent_availability_for_dispatch == "available"


def test_call_queue_agent_queue_list_int_preserved():
    """probe 141: queue_list is int 2001 (NOT str). Bulk-endpoint summary field."""
    body = load_fixture("agents_bulk_abcrefrigeration_com.json")
    agent = CallQueueAgent.model_validate(body[0])
    assert agent.queue_list == 2001
    assert isinstance(agent.queue_list, int)
    assert agent.queue_list_status == "immediate"


def test_call_queue_agent_parses_per_queue_shape_without_summary():
    """Same model handles per-queue endpoint records (no queue_list fields)."""
    record = {
        "domain": "x",
        "callqueue": "2001",
        "callqueue-agent-id": "sip:100a@x",
        "login-username": "100@x",
    }
    agent = CallQueueAgent.model_validate(record)
    assert agent.queue_list is None
    assert agent.queue_list_status is None


def test_call_queue_agent_sip_uri_is_primary_identity():
    """Multiple agents per user (a/c/i suffixes) — SIP URI is unique."""
    body = load_fixture("agents_bulk_abcrefrigeration_com.json")
    sip_ids = {CallQueueAgent.model_validate(a).callqueue_agent_id for a in body}
    assert len(sip_ids) == len(body)  # all unique


def test_call_queue_agent_parses_offnet_record_without_login_username():
    """Offnet entries in /agents — external phone numbers in the queue's
    call list — have no login-username. Live-surfaced on prod 2026-05-24
    by myvoip.mv (the model previously required login-username and
    crashed the entire preflight). Pin the shape so the next required-
    field tightening fails fast."""
    record = {
        "domain": "myvoip.mv",
        "callqueue": "2001",
        "callqueue-agent-id": "sip:18005551234@external",
        # NO login-username key
    }
    agent = CallQueueAgent.model_validate(record)
    assert agent.login_username is None


# ----- List-endpoint contract tests (URL params, envelopes, pagination) -----


async def test_list_users_query_string_matches_spec(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)
    captured: dict[str, str] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/users":
            captured.update(dict(req.url.params))
            return json_response([])
        return error_response(500)

    client = _client(redis_client, handler)
    await client.list_users("claude.com.mv")
    assert captured["start"] == "0"
    assert captured["limit"] == "100"
    assert "show_all_personal" not in captured


async def test_list_users_envelope_shape_entity_named(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)
    body = load_fixture("users_claude_com_mv.json")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        return json_response({"users": body})

    client = _client(redis_client, handler)
    result = await client.list_users("claude.com.mv")
    assert len(result) == 1


async def test_list_users_envelope_shape_generic_data_wrapper(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)
    body = load_fixture("users_claude_com_mv.json")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        return json_response({"data": body})

    client = _client(redis_client, handler)
    result = await client.list_users("claude.com.mv")
    assert len(result) == 1


async def test_list_users_unknown_envelope_raises_invalid_response(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        return json_response({"unexpected": "shape"})

    client = _client(redis_client, handler)
    with pytest.raises(NetSapiensInvalidResponse):
        await client.list_users("claude.com.mv")


async def test_list_users_empty_list(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        return json_response([])

    client = _client(redis_client, handler)
    assert await client.list_users("empty.example.com") == []


async def test_list_users_auto_paginates(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)
    one = load_fixture("users_claude_com_mv.json")[0]
    page1 = [dict(one, user=f"u{i:03d}", **{"login-username": f"u{i:03d}@x"}) for i in range(100)]
    page2 = [dict(one, user="final", **{"login-username": "final@x"})]

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/users":
            start = int(req.url.params.get("start", "-1"))
            if start == 0:
                return json_response(page1)
            if start == 100:
                return json_response(page2)
            return json_response([])
        return error_response(500)

    client = _client(redis_client, handler)
    result = await client.list_users("claude.com.mv")
    assert len(result) == 101
    assert result[-1].user == "final"


async def test_list_auto_attendants_uses_correct_path(monkeypatch, redis_client):
    """URL-contract spot-check for /autoattendants endpoint."""
    _patch_decrypt(monkeypatch)
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        seen.append(req.url.path)
        return json_response([])

    client = _client(redis_client, handler)
    await client.list_auto_attendants("claude.com.mv")
    assert seen == ["/ns-api/v2/domains/claude.com.mv/autoattendants"]


async def test_list_call_queues_uses_correct_path(monkeypatch, redis_client):
    """URL-contract spot-check for /callqueues endpoint."""
    _patch_decrypt(monkeypatch)
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        seen.append(req.url.path)
        return json_response([])

    client = _client(redis_client, handler)
    await client.list_call_queues("claude.com.mv")
    assert seen == ["/ns-api/v2/domains/claude.com.mv/callqueues"]


async def test_list_agents_uses_bulk_endpoint_path(monkeypatch, redis_client):
    """URL-contract spot-check for /agents bulk endpoint (Section 4 D3)."""
    _patch_decrypt(monkeypatch)
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        seen.append(req.url.path)
        return json_response([])

    client = _client(redis_client, handler)
    await client.list_agents("claude.com.mv")
    assert seen == ["/ns-api/v2/domains/claude.com.mv/agents"]
