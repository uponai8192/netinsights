"""Tests for Phase 2-iv Pydantic shapes (Phone, UserDevice) +
NetSapiensClient list methods (list_phones, list_user_devices).

11 Pydantic model-shape tests cover field-name kebab→snake mapping,
extra="allow" overflow (Discipline 17 decorated keys, device25-48
placeholders), polymorphic caller_id_number_emergency
(str|int|None), and validation behavior on real probe data.

7 client-contract tests cover list-endpoint envelope shapes,
pagination, query-string params, URL encoding, and the
single-canonical-list-payload discipline (no detail endpoint).
"""

from __future__ import annotations

import json
from dataclasses import dataclass

import fakeredis.aioredis
import httpx
import pytest
from pydantic import ValidationError

from app.engine.netsapiens import auth as ns_auth
from app.engine.netsapiens.client import NetSapiensClient
from app.engine.netsapiens.errors import NetSapiensInvalidResponse
from app.engine.netsapiens.models import Phone, UserDevice
from app.engine.netsapiens.paths import user_devices_path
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


_VALID_PAYLOAD = {"client_id": "c", "client_secret": "s", "username": "u", "password": "p"}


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


def _make_client_with_handler(redis, handler) -> tuple[NetSapiensClient, list[httpx.Request]]:
    transport, seen = make_mock_transport(handler)
    return NetSapiensClient(_FakeCredential(), redis, transport=transport), seen


# ----- Pydantic model-shape tests (11) ---------------------------------------


def test_phone_parses_probe_144_first_record_72_fields() -> None:
    records = load_fixture("phones_abcrefrigeration_com.json")
    phone = Phone.model_validate(records[0])
    assert phone.device_provisioning_mac_address == "249ad880eb87"
    assert phone.device_models_brand_and_model == "Yealink SIP-T54W"
    assert phone.reseller == "AxtelConsulting"
    assert phone.domain == "abcrefrigeration.com"
    # raw bag preserves verbatim source
    assert phone.raw["device-provisioning-mac-address"] == "249ad880eb87"
    assert len(phone.raw) == 72


def test_phone_mac_required() -> None:
    with pytest.raises(ValidationError) as ei:
        Phone.model_validate({"domain": "x"})
    assert "device-provisioning-mac-address" in str(
        ei.value
    ).lower() or "device_provisioning_mac_address" in str(ei.value)


def test_phone_extra_allow_preserves_decorated_shared_line_keys() -> None:
    records = load_fixture("phones_abcrefrigeration_com.json")
    phone = Phone.model_validate(records[0])
    # The decorated key (with ; and == in the key name itself) lives in raw
    decorated = "device-provisioning-sip-uri-1-shared-line-enabled;private==no;shared==yes"
    assert decorated in phone.raw
    assert phone.raw[decorated] == "private"


def test_phone_extra_allow_preserves_device25_through_device48() -> None:
    records = load_fixture("phones_abcrefrigeration_com.json")
    phone = Phone.model_validate(records[0])
    for i in range(25, 49):
        key = f"device{i}"
        assert key in phone.raw, f"placeholder field {key} dropped from raw"


def test_user_device_parses_probe_147_rec_0_yealink() -> None:
    records = load_fixture("user_devices_shawna_abcref.json")
    d = UserDevice.model_validate(records[0])
    assert d.device == "221c"
    assert d.device_provisioning_mac_address == "249ad880eb05"
    assert d.device_sip_registration_user_agent == "Yealink SIP-T54W 96.86.0.75"
    assert d.device_sip_registration_state == "registered"
    assert d.emergency_address_id == "a-6627b668a754f"


def test_user_device_parses_probe_147_rec_1_acrobits() -> None:
    records = load_fixture("user_devices_shawna_abcref.json")
    d = UserDevice.model_validate(records[1])
    assert d.device == "221a"
    assert d.device_provisioning_mac_address is None
    assert d.device_sip_registration_user_agent == "Acrobits SIPIS"


def test_user_device_parses_probe_147_rec_2_netsapiens_ios() -> None:
    records = load_fixture("user_devices_shawna_abcref.json")
    d = UserDevice.model_validate(records[2])
    assert d.device == "221i"
    assert "iOS" in (d.device_sip_registration_user_agent or "")


def test_user_device_parses_probe_147_rec_3_ghost() -> None:
    records = load_fixture("user_devices_shawna_abcref.json")
    d = UserDevice.model_validate(records[3])
    assert d.device == "221"
    assert d.device_provisioning_mac_address is None
    assert d.device_sip_registration_state == "unregistered"


def test_user_device_caller_id_number_emergency_accepts_int() -> None:
    d = UserDevice.model_validate(
        {"domain": "x", "user": "1", "device": "1", "caller-id-number-emergency": 6107606020}
    )
    assert d.caller_id_number_emergency == 6107606020
    assert isinstance(d.caller_id_number_emergency, int)


def test_user_device_caller_id_number_emergency_accepts_str() -> None:
    d = UserDevice.model_validate(
        {"domain": "x", "user": "1", "device": "1", "caller-id-number-emergency": "6107606020"}
    )
    assert d.caller_id_number_emergency == "6107606020"
    assert isinstance(d.caller_id_number_emergency, str)


def test_user_device_caller_id_number_emergency_accepts_none() -> None:
    d = UserDevice.model_validate({"domain": "x", "user": "1", "device": "1"})
    assert d.caller_id_number_emergency is None


# ----- List-endpoint contract tests (7) --------------------------------------


async def test_list_phones_query_string_matches_spec(monkeypatch, redis_client) -> None:
    _patch_decrypt(monkeypatch)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == "/ns-api/v2/domains/d.example/phones":
            assert req.url.params.get("start") == "0"
            assert req.url.params.get("limit") == "100"
            assert "show_all_personal" not in req.url.params  # gotcha #9 guard
            return json_response([])
        return error_response(500)

    client, _ = _make_client_with_handler(redis_client, handler)
    assert await client.list_phones("d.example") == []


async def test_list_phones_envelope_entity_named(monkeypatch, redis_client) -> None:
    _patch_decrypt(monkeypatch)
    records = load_fixture("phones_abcrefrigeration_com.json")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path.endswith("/phones"):
            return json_response({"phones": records})
        return error_response(500)

    client, _ = _make_client_with_handler(redis_client, handler)
    result = await client.list_phones("abcrefrigeration.com")
    assert len(result) == 3
    assert all(isinstance(p, Phone) for p in result)


async def test_list_phones_envelope_generic_data_wrapper(monkeypatch, redis_client) -> None:
    _patch_decrypt(monkeypatch)
    records = load_fixture("phones_abcrefrigeration_com.json")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path.endswith("/phones"):
            return json_response({"data": records})
        return error_response(500)

    client, _ = _make_client_with_handler(redis_client, handler)
    result = await client.list_phones("abcrefrigeration.com")
    assert len(result) == 3


async def test_list_phones_unknown_envelope_raises(monkeypatch, redis_client) -> None:
    _patch_decrypt(monkeypatch)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path.endswith("/phones"):
            return json_response({"unexpected_wrapper_key": []})
        return error_response(500)

    client, _ = _make_client_with_handler(redis_client, handler)
    with pytest.raises(NetSapiensInvalidResponse):
        await client.list_phones("d.example")


async def test_list_phones_empty_list(monkeypatch, redis_client) -> None:
    """Probe 143 shape: status=200, body=[] for domains with zero phones."""
    _patch_decrypt(monkeypatch)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path.endswith("/phones"):
            return json_response([])
        return error_response(500)

    client, _ = _make_client_with_handler(redis_client, handler)
    assert await client.list_phones("claude.com.mv") == []


async def test_list_phones_auto_paginates(monkeypatch, redis_client) -> None:
    _patch_decrypt(monkeypatch)
    records = load_fixture("phones_abcrefrigeration_com.json")
    # Build a 150-record dataset to force 2 pages at page_size=100
    big = records * 50  # 3 * 50 = 150

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path.endswith("/phones"):
            start = int(req.url.params.get("start", "0"))
            limit = int(req.url.params.get("limit", "100"))
            return json_response(big[start : start + limit])
        return error_response(500)

    client, seen = _make_client_with_handler(redis_client, handler)
    result = await client.list_phones("d.example")
    assert len(result) == 150
    # 1 token + 2 page requests
    phones_calls = [r for r in seen if r.url.path.endswith("/phones")]
    assert len(phones_calls) == 2


def test_list_user_devices_path_includes_url_encoded_user_ext() -> None:
    """Verifies user_devices_path properly URL-encodes the ext segment."""
    path = user_devices_path("abcrefrigeration.com", "221c")
    assert path == "/ns-api/v2/domains/abcrefrigeration.com/users/221c/devices"
    # ext with special chars gets quoted
    path_special = user_devices_path("d.example", "user@special")
    assert "%40" in path_special  # @ → %40


# ============================================================================
# Phase 2-iv.2 Category A — Pydantic Address sentinel-shape tests
# ============================================================================


from app.engine.netsapiens.models import Address  # noqa: E402


@pytest.mark.parametrize(
    "fixture_name,expected_user_value",
    [
        ("address_domain_default.json", "*"),
        ("address_user_scope_override.json", "221"),
        ("address_device_scope_override.json", "221"),
        ("address_caller_id_endpoint.json", "address_endpoint"),
    ],
    ids=["domain-default", "user-scope", "device-scope", "caller-id"],
)
def test_address_parses_sentinel_shapes(fixture_name, expected_user_value):
    """Verifies Address Pydantic model handles all 3 sentinel shapes
    (per Phase 2-iv.2 Section 1 D10): "*", "<ext>", "address_endpoint".

    user-scope and device-scope fixtures are structurally identical at
    the Pydantic layer (per Section 1 Q2 finding — scope is NOT a
    property of the address record). Both are retained as fixture-drift
    insurance: if future source-API changes diverge the shapes (e.g., a
    new device-only field appears), this test catches the regression at
    Pydantic-parse time.
    """
    record = load_fixture(fixture_name)
    address = Address.model_validate(record)
    assert address.user == expected_user_value
    # Required Address fields populated regardless of scope
    assert address.domain == "abcrefrigeration.com"
    assert address.emergency_address_id == record["emergency-address-id"]


def test_address_caller_id_endpoint_parses_with_extra_allow():
    """Verifies that loading the caller_id register fixture
    (6107606020 record) through the Address Pydantic model preserves
    the full source record via extra="allow" (Discipline 17).

    Specifically asserts that fields not declared on the Address class
    — observed on the caller_id register record per probe_show_all_field_shapes.py
    (e.g., the 5-digit address-postal-code variant "18088" vs other records'
    ZIP+4 "18088-9107", and the "United States" full-name country
    abbreviation that diverges from the "US" used on other records) —
    survive the validation round-trip and are accessible via the
    raw bag captured by the _NSModel before-validator.
    """
    record = load_fixture("address_caller_id_endpoint.json")
    address = Address.model_validate(record)

    # Sentinel markers from Section 1 Q3
    assert address.user == "address_endpoint"
    assert address.address_name == "address_endpoint"
    assert address.emergency_address_id == "6107606020"  # phone-number format

    # Divergent fields surfaced via extra="allow" → raw bag
    # 5-digit postal vs ZIP+4 on other records
    assert address.address_postal_code == "18088"
    assert address.raw["address-postal-code"] == "18088"

    # "United States" full name vs "US" on other records
    assert address.address_country_abbreviation == "United States"
    assert address.raw["address-country-abbreviation"] == "United States"
