"""Tests for NetSapiensClient.list_phone_numbers / get_phone_number."""

from __future__ import annotations

import json
from dataclasses import dataclass

import fakeredis.aioredis
import httpx
import pytest

from app.engine.netsapiens import auth as ns_auth
from app.engine.netsapiens.client import NetSapiensClient
from app.engine.netsapiens.errors import (
    NetSapiensInvalidResponse,
    NetSapiensNotFound,
)
from app.engine.netsapiens.models import PhoneNumber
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


# ----- list_phone_numbers -----------------------------------------------------


async def test_list_phone_numbers_parses_fixture(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)
    body = load_fixture("phonenumbers_claude_com_mv.json")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/phonenumbers":
            return json_response(body)
        return error_response(500)

    client = _client_with_handler(redis_client, handler)
    result = await client.list_phone_numbers("claude.com.mv")

    assert len(result) == 2
    first = result[0]
    assert first.phonenumber == "14125551212"
    assert first.domain == "claude.com.mv"
    assert first.dest_user == "1000"
    assert first.dest_type == "user"
    assert first.dial_policy == "US and Canada"
    assert first.dial_rule_application == "to-user"
    assert first.dial_rule_parameter == "1000"
    assert first.enable == "yes"
    # raw captured verbatim
    assert first.raw["dest-user"] == "1000"


async def test_list_phone_numbers_query_string_matches_spec(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)
    captured: dict[str, str] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/phonenumbers":
            captured.update(dict(req.url.params))
            return json_response([])
        return error_response(500)

    client = _client_with_handler(redis_client, handler)
    await client.list_phone_numbers("claude.com.mv")

    assert captured["start"] == "0"
    assert captured["limit"] == "100"
    # No show_all_personal (the Phase 2-i trap door).
    assert "show_all_personal" not in captured


async def test_list_phone_numbers_envelope_shape_entity_named(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)
    body = load_fixture("phonenumbers_claude_com_mv.json")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        return json_response({"phonenumbers": body})

    client = _client_with_handler(redis_client, handler)
    result = await client.list_phone_numbers("claude.com.mv")
    assert len(result) == 2
    assert result[1].phonenumber == "14125551213"


async def test_list_phone_numbers_envelope_shape_generic_data_wrapper(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)
    body = load_fixture("phonenumbers_claude_com_mv.json")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        return json_response({"data": body})

    client = _client_with_handler(redis_client, handler)
    result = await client.list_phone_numbers("claude.com.mv")
    assert len(result) == 2


async def test_list_phone_numbers_unknown_envelope_raises_invalid_response(
    monkeypatch, redis_client
):
    _patch_decrypt(monkeypatch)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        return json_response({"unexpected": "shape"})

    client = _client_with_handler(redis_client, handler)
    with pytest.raises(NetSapiensInvalidResponse):
        await client.list_phone_numbers("claude.com.mv")


async def test_list_phone_numbers_empty_list(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        return json_response([])

    client = _client_with_handler(redis_client, handler)
    result = await client.list_phone_numbers("empty.example.com")
    assert result == []


async def test_list_phone_numbers_auto_paginates(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)
    one = load_fixture("phonenumbers_claude_com_mv.json")[0]
    page1 = [dict(one, phonenumber=f"1412555{i:04d}") for i in range(100)]
    page2 = [dict(one, phonenumber="14125559999")]

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/phonenumbers":
            start = int(req.url.params.get("start", "-1"))
            if start == 0:
                return json_response(page1)
            if start == 100:
                return json_response(page2)
            return json_response([])
        return error_response(500)

    client = _client_with_handler(redis_client, handler)
    result = await client.list_phone_numbers("claude.com.mv")
    assert len(result) == 101
    assert result[-1].phonenumber == "14125559999"


# ----- get_phone_number -------------------------------------------------------


async def test_get_phone_number_parses_record(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)
    body = load_fixture("phonenumbers_claude_com_mv.json")[0]

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/phonenumbers/14125551212":
            return json_response(body)
        return error_response(500)

    client = _client_with_handler(redis_client, handler)
    pn = await client.get_phone_number("claude.com.mv", "14125551212")
    assert pn.phonenumber == "14125551212"
    assert pn.dest_user == "1000"


async def test_get_phone_number_404_raises_not_found(monkeypatch, redis_client):
    _patch_decrypt(monkeypatch)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        return error_response(404, code=404, message="not found")

    client = _client_with_handler(redis_client, handler)
    with pytest.raises(NetSapiensNotFound):
        await client.get_phone_number("claude.com.mv", "missing")


# ----- polymorphic user-input field coverage ---------------------------------
# See dial-rule tests for the rationale (HANDOFF.md "Polymorphic user-input
# fields"). Paired int + str coverage to keep the union explicit.


_PHONE_NUMBER_BASE = {
    "phonenumber": "14125551212",
    "domain": "claude.com.mv",
}


def test_phone_number_accepts_int_dest_user():
    """A numeric extension like 1000 arrives as JSON int."""
    record = dict(_PHONE_NUMBER_BASE)
    record["dest-user"] = 1000
    pn = PhoneNumber.model_validate(record)
    assert pn.dest_user == 1000
    assert isinstance(pn.dest_user, int)


def test_phone_number_accepts_str_dest_user():
    """A named target like 'support-queue' arrives as str."""
    record = dict(_PHONE_NUMBER_BASE)
    record["dest-user"] = "support-queue"
    pn = PhoneNumber.model_validate(record)
    assert pn.dest_user == "support-queue"


def test_phone_number_accepts_int_dial_rule_parameter():
    record = dict(_PHONE_NUMBER_BASE)
    record["dial-rule-parameter"] = 1000
    pn = PhoneNumber.model_validate(record)
    assert pn.dial_rule_parameter == 1000


def test_phone_number_accepts_str_dial_rule_parameter():
    record = dict(_PHONE_NUMBER_BASE)
    record["dial-rule-parameter"] = "voicemail-100"
    pn = PhoneNumber.model_validate(record)
    assert pn.dial_rule_parameter == "voicemail-100"


def test_phone_number_accepts_int_dial_translation():
    record = dict(_PHONE_NUMBER_BASE)
    record["dial-translation"] = 4125551212
    pn = PhoneNumber.model_validate(record)
    assert pn.dial_translation == 4125551212


def test_phone_number_accepts_str_dial_translation():
    record = dict(_PHONE_NUMBER_BASE)
    record["dial-translation"] = "<OwnDomain>"
    pn = PhoneNumber.model_validate(record)
    assert pn.dial_translation == "<OwnDomain>"
