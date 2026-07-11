"""Tests for the per-row shared-DEK envelope helpers and the
Discipline 18 invariant.

Covers:
- encrypt_row_fields round-trip (single + multi-field shared DEK)
- empty/all-None plaintexts → no KMS call, no DEK consumption
- decrypt_row_fields partial / empty inputs
- Discipline 18 invariant (encrypted_dek non-empty iff any plaintext
  was present)

KMS calls go to LocalStack via the project's existing _get_kms_client
plumbing. The dev environment must have the CMK bootstrapped
(just bootstrap-kms).
"""

from __future__ import annotations

from app.services.encryption import (
    decrypt_row_fields,
    encrypt_row_fields,
)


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


async def test_discipline_18_invariant_dek_required_when_any_field_present() -> None:
    """encrypted_dek non-empty iff any plaintext present (bare helper)."""
    dek_with, envs_with = await encrypt_row_fields({"a": b"plain"})
    assert dek_with != b"" and envs_with != {}
    dek_empty, envs_empty = await encrypt_row_fields({"a": None})
    assert dek_empty == b"" and envs_empty == {}
