"""Tests for the per-row shared-DEK envelope helpers and the
Discipline 18 invariant + Discipline 12 raw-response redaction
contract.

11 tests cover:
- encrypt_row_fields round-trip (single + multi-field shared DEK)
- empty/all-None plaintexts → no KMS call, no DEK consumption
- decrypt_row_fields partial / empty inputs
- Discipline 12 sentinel redaction in raw_response (only when
  _present=True)
- A6 present-flag boundary (None, "", "  ", "x")
- Discipline 18 invariant (encrypted_dek non-empty iff any plaintext
  was present)

KMS calls go to LocalStack via the project's existing _get_kms_client
plumbing. The dev environment must have the netsapiens-migration-tool
CMK bootstrapped (just bootstrap-kms).
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from app.engine.netsapiens.models import Phone, UserDevice
from app.services.encryption import (
    decrypt_row_fields,
    encrypt_row_fields,
)
from app.services.preflight import _phone_to_row, _user_device_to_row


async def test_encrypt_row_fields_round_trip_single_field() -> None:
    dek, envelopes = await encrypt_row_fields({"pwd": b"secret-123"})
    assert dek != b""
    assert set(envelopes.keys()) == {"pwd"}
    assert envelopes["pwd"].encrypted != b"secret-123"
    recovered = await decrypt_row_fields(dek, envelopes)
    assert recovered == {"pwd": b"secret-123"}


async def test_encrypt_row_fields_round_trip_multi_field_shared_dek() -> None:
    """Two fields encrypted under ONE encrypted_dek per Discipline 13."""
    dek, envelopes = await encrypt_row_fields({"pp": b"plaintext-pp", "sp": b"plaintext-sp"})
    assert dek != b""
    assert set(envelopes.keys()) == {"pp", "sp"}
    # Each field has its own IV (per AES-GCM safety) but they share the DEK
    assert envelopes["pp"].iv != envelopes["sp"].iv
    recovered = await decrypt_row_fields(dek, envelopes)
    assert recovered == {"pp": b"plaintext-pp", "sp": b"plaintext-sp"}


async def test_encrypt_row_fields_empty_plaintexts_returns_no_dek_no_envelopes() -> None:
    dek, envelopes = await encrypt_row_fields({})
    assert dek == b""
    assert envelopes == {}


async def test_encrypt_row_fields_none_value_excluded_from_envelopes() -> None:
    """{'a': None} → (b'', {}) — None values filtered out, no DEK."""
    dek, envelopes = await encrypt_row_fields({"a": None, "b": None})
    assert dek == b""
    assert envelopes == {}


async def test_decrypt_row_fields_partial_envelopes() -> None:
    """Encrypt 2 fields, decrypt only 1 (caller passes one envelope)."""
    dek, envelopes = await encrypt_row_fields({"pp": b"v1", "sp": b"v2"})
    only_pp = {"pp": envelopes["pp"]}
    recovered = await decrypt_row_fields(dek, only_pp)
    assert recovered == {"pp": b"v1"}


async def test_decrypt_row_fields_empty_envelopes_no_kms_call() -> None:
    """decrypt_row_fields(dek, {}) returns {} without invoking KMS."""
    # Pass a non-empty dek bytes blob to prove the helper doesn't unwrap it
    # when envelopes is empty (early-return guard).
    result = await decrypt_row_fields(b"not-a-real-dek-but-skipped", {})
    assert result == {}


async def test_raw_response_redaction_present_field_replaced_with_sentinel() -> None:
    """Discipline 12: when password is present, raw_response shows [ENCRYPTED]."""

    class _MockRun:
        id = uuid4()

    class _MockDomain:
        id = uuid4()
        source_domain = "x.test"

    phone = Phone.model_validate(
        {
            "domain": "x.test",
            "device-provisioning-mac-address": "aabbccddeeff",
            "device-provisioning-password": "real-secret",
        }
    )
    row = await _phone_to_row(_MockRun, _MockDomain, uuid4(), phone)
    assert row.device_provisioning_password_present is True
    assert row.raw_response["device-provisioning-password"] == "[ENCRYPTED]"


async def test_raw_response_redaction_absent_field_unchanged() -> None:
    """When source field is None (missing), raw_response key absent / unchanged."""

    class _MockRun:
        id = uuid4()

    class _MockDomain:
        id = uuid4()
        source_domain = "x.test"

    phone = Phone.model_validate(
        {"domain": "x.test", "device-provisioning-mac-address": "aabbccddeeff"}
    )
    row = await _phone_to_row(_MockRun, _MockDomain, uuid4(), phone)
    assert row.device_provisioning_password_present is False
    # exclude_none=False preserves None, but the key is not [ENCRYPTED].
    assert row.raw_response.get("device-provisioning-password") != "[ENCRYPTED]"


async def test_raw_response_redaction_empty_string_field_unchanged() -> None:
    """A6 lock: empty-string password → _present=False, no redaction."""

    class _MockRun:
        id = uuid4()

    class _MockDomain:
        id = uuid4()
        source_domain = "x.test"

    phone = Phone.model_validate(
        {
            "domain": "x.test",
            "device-provisioning-mac-address": "aabbccddeeff",
            "device-provisioning-password": "",
        }
    )
    row = await _phone_to_row(_MockRun, _MockDomain, uuid4(), phone)
    assert row.device_provisioning_password_present is False
    # Empty source string passed through verbatim, NOT redacted.
    assert row.raw_response["device-provisioning-password"] == ""


@pytest.mark.parametrize(
    ("password", "expected_present"),
    [
        (None, False),
        ("", False),
        ("   ", False),  # whitespace-only → not present (A6)
        ("x", True),
    ],
    ids=["none", "empty", "whitespace_only", "non_empty"],
)
async def test_present_flag_true_iff_non_empty_non_null(
    password: str | None, expected_present: bool
) -> None:
    """A6 boundary contract: present iff truthy AND stripped non-empty."""

    class _MockRun:
        id = uuid4()

    class _MockDomain:
        id = uuid4()
        source_domain = "x.test"

    payload: dict = {"domain": "x.test", "device-provisioning-mac-address": "aa"}
    if password is not None:
        payload["device-provisioning-password"] = password
    phone = Phone.model_validate(payload)
    row = await _phone_to_row(_MockRun, _MockDomain, uuid4(), phone)
    assert row.device_provisioning_password_present is expected_present


async def test_discipline_18_invariant_dek_required_when_any_field_present() -> None:
    """encrypted_dek non-NULL iff any *_present=True.

    Verified across both row builders + the bare helper. With at
    least one non-None plaintext: dek != b''. With all-None:
    dek == b''.
    """
    # Bare helper invariant
    dek_with, envs_with = await encrypt_row_fields({"a": b"plain"})
    assert dek_with != b"" and envs_with != {}
    dek_empty, envs_empty = await encrypt_row_fields({"a": None})
    assert dek_empty == b"" and envs_empty == {}

    # Row-builder side: user_device has 2 secret fields; encrypted_dek
    # must be non-None iff at least one of the _present flags is True.
    class _MockRun:
        id = uuid4()

    class _MockUser:
        id = uuid4()
        preflight_domain_id = uuid4()
        source_domain = "x.test"
        source_user_ext = "1"

    # Both passwords present → dek present
    d_both = UserDevice.model_validate(
        {
            "domain": "x.test",
            "user": "1",
            "device": "1c",
            "device-provisioning-password": "p1",
            "device-sip-registration-password": "p2",
        }
    )
    row_both = await _user_device_to_row(
        _MockRun,
        _MockUser,
        uuid4(),
        d_both,
        variant="physical_phone_active",
        is_destination_writable=True,
    )
    assert row_both.encrypted_dek is not None
    assert row_both.device_provisioning_password_present is True
    assert row_both.device_sip_registration_password_present is True

    # Neither password present → dek None
    d_none = UserDevice.model_validate({"domain": "x.test", "user": "1", "device": "1c"})
    row_none = await _user_device_to_row(
        _MockRun,
        _MockUser,
        uuid4(),
        d_none,
        variant="acrobits_softphone",
        is_destination_writable=False,
    )
    assert row_none.encrypted_dek is None
    assert row_none.device_provisioning_password_present is False
    assert row_none.device_sip_registration_password_present is False
