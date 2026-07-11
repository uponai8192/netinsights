"""Tests for NetSapiensClient.list_dial_rules.

The dial-rules path embeds the domain twice (``/domains/{d}/dialplans/{d}/dialrules``)
so URL construction is asserted explicitly here.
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
from app.engine.netsapiens.models import DialRule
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


_EXPECTED_PATH = "/ns-api/v2/domains/claude.com.mv/dialplans/claude.com.mv/dialrules"


async def test_list_dial_rules_url_path_doubles_the_domain(monkeypatch, redis_client):
    """Dial rules live under the in-domain dial-plan. The path includes
    the domain name twice — once for the domain segment, once for the
    dial-plan name. This test is the URL contract.
    """
    _patch_decrypt(monkeypatch)
    seen_paths: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        seen_paths.append(req.url.path)
        return json_response([])

    client = _client_with_handler(redis_client, handler)
    await client.list_dial_rules("claude.com.mv")
    assert seen_paths == [_EXPECTED_PATH]


async def test_list_dial_rules_parses_fixture(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)
    body = load_fixture("dialrules_claude_com_mv.json")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == _EXPECTED_PATH:
            return json_response(body)
        return error_response(500)

    client = _client_with_handler(redis_client, handler)
    rules = await client.list_dial_rules("claude.com.mv")
    assert len(rules) == 5
    first = rules[0]
    assert first.dialrule == "MTQxMjU1NTEyMTJfdG8tdXNlcl8x"
    assert first.dial_plan == "claude.com.mv"
    assert first.dial_rule_matching_to_uri == "14125551212_to-user_1"
    assert first.dial_rule_application == "to-user"
    assert first.priority == 10
    assert first.time_frame == "Business Hours"
    assert first.enable == "yes"


async def test_list_dial_rules_query_string_matches_spec(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)
    captured: dict[str, str] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == _EXPECTED_PATH:
            captured.update(dict(req.url.params))
            return json_response([])
        return error_response(500)

    client = _client_with_handler(redis_client, handler)
    await client.list_dial_rules("claude.com.mv")

    assert captured["start"] == "0"
    assert captured["limit"] == "100"
    assert "show_all_personal" not in captured


async def test_list_dial_rules_envelope_shape_entity_named(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)
    body = load_fixture("dialrules_claude_com_mv.json")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        return json_response({"dialrules": body})

    client = _client_with_handler(redis_client, handler)
    result = await client.list_dial_rules("claude.com.mv")
    assert len(result) == 5


async def test_list_dial_rules_envelope_shape_generic_data_wrapper(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)
    body = load_fixture("dialrules_claude_com_mv.json")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        return json_response({"data": body})

    client = _client_with_handler(redis_client, handler)
    result = await client.list_dial_rules("claude.com.mv")
    assert len(result) == 5


async def test_list_dial_rules_unknown_envelope_raises_invalid_response(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        return json_response({"unexpected": "shape"})

    client = _client_with_handler(redis_client, handler)
    with pytest.raises(NetSapiensInvalidResponse):
        await client.list_dial_rules("claude.com.mv")


async def test_list_dial_rules_empty_list(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        return json_response([])

    client = _client_with_handler(redis_client, handler)
    result = await client.list_dial_rules("claude.com.mv")
    assert result == []


async def test_list_dial_rules_auto_paginates(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)
    one = load_fixture("dialrules_claude_com_mv.json")[0]
    page1 = [dict(one, dialrule=f"r-{i:03d}") for i in range(100)]
    page2 = [dict(one, dialrule="r-final")]

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == _EXPECTED_PATH:
            start = int(req.url.params.get("start", "-1"))
            if start == 0:
                return json_response(page1)
            if start == 100:
                return json_response(page2)
            return json_response([])
        return error_response(500)

    client = _client_with_handler(redis_client, handler)
    result = await client.list_dial_rules("claude.com.mv")
    assert len(result) == 101
    assert result[-1].dialrule == "r-final"


# ----- polymorphic user-input field coverage ---------------------------------
# Banked discipline (HANDOFF.md "Polymorphic user-input fields"): NetSapiens
# returns user-input identifiers in whatever JSON type the original input
# used. A numeric extension arrives as ``int``, a named target as ``str``,
# substitution tokens as ``str``. The model must accept all of them; the
# service layer coerces to str at DB write. These tests are paired
# (int + str + token) to make the polymorphism explicit so a future
# refactor that narrows the union back to ``str | None`` fails loudly.


_DIAL_RULE_BASE = {
    "dialrule": "rule-id-1",
    "domain": "claude.com.mv",
    "dial-plan": "claude.com.mv",
    "dial-rule-description": "test",
    "dial-rule-application": "to-user",
    "priority": 10,
    "enable": "yes",
}


def test_dial_rule_accepts_int_translation_source_user():
    """The exact regression case from live verification bug #4.

    Viirtue returned ``dial-rule-translation-source-user=100`` (int) on a
    real CID rewrite rule. Original 2-ii model failed validation.
    """
    record = dict(_DIAL_RULE_BASE)
    record["dial-rule-translation-source-user"] = 100
    rule = DialRule.model_validate(record)
    assert rule.dial_rule_translation_source_user == 100
    assert isinstance(rule.dial_rule_translation_source_user, int)
    assert rule.raw["dial-rule-translation-source-user"] == 100


def test_dial_rule_accepts_str_translation_source_user():
    """Paired symmetry: the same field must still accept str."""
    record = dict(_DIAL_RULE_BASE)
    record["dial-rule-translation-source-user"] = "<OwnDomain>"
    rule = DialRule.model_validate(record)
    assert rule.dial_rule_translation_source_user == "<OwnDomain>"
    assert isinstance(rule.dial_rule_translation_source_user, str)


def test_dial_rule_accepts_int_translation_destination_user():
    record = dict(_DIAL_RULE_BASE)
    record["dial-rule-translation-destination-user"] = 1000
    rule = DialRule.model_validate(record)
    assert rule.dial_rule_translation_destination_user == 1000


def test_dial_rule_accepts_str_translation_destination_user():
    record = dict(_DIAL_RULE_BASE)
    record["dial-rule-translation-destination-user"] = "support-queue"
    rule = DialRule.model_validate(record)
    assert rule.dial_rule_translation_destination_user == "support-queue"


def test_dial_rule_accepts_int_parameter():
    record = dict(_DIAL_RULE_BASE)
    record["dial-rule-parameter"] = 1000
    rule = DialRule.model_validate(record)
    assert rule.dial_rule_parameter == 1000


def test_dial_rule_accepts_str_parameter():
    record = dict(_DIAL_RULE_BASE)
    record["dial-rule-parameter"] = "voicemail-box-100"
    rule = DialRule.model_validate(record)
    assert rule.dial_rule_parameter == "voicemail-box-100"


def test_dial_rule_accepts_substitution_token_translation_source_name():
    """NMS dial-translation grammar: substitution tokens like
    ``"<CallerCidEmgr>"`` or ``"[*]"`` arrive as plain strings.
    """
    record = dict(_DIAL_RULE_BASE)
    record["dial-rule-translation-source-name"] = "<CallerCidEmgr>"
    rule = DialRule.model_validate(record)
    assert rule.dial_rule_translation_source_name == "<CallerCidEmgr>"


def test_dial_rule_accepts_wildcard_matching_to_user():
    record = dict(_DIAL_RULE_BASE)
    record["dial-rule-matching-to-user"] = "*"
    rule = DialRule.model_validate(record)
    assert rule.dial_rule_matching_to_user == "*"


def test_dial_rule_accepts_int_matching_to_uri():
    """``dial-rule-matching-to-uri`` is widened because, while typically
    str-shaped, the field can in principle carry a pure-int target on
    rewrite rules. Widening is defensive; the strict
    ``_extract_did_from_match_to_uri`` helper handles int safely (returns
    None — no underscore).
    """
    record = dict(_DIAL_RULE_BASE)
    record["dial-rule-matching-to-uri"] = 911
    rule = DialRule.model_validate(record)
    assert rule.dial_rule_matching_to_uri == 911
