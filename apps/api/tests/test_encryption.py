"""Encryption service round-trip and tampering tests.

Requires LocalStack KMS running on localhost:4566 (started by `just dev` or
`just test`). The autouse fixture below idempotently ensures the alias the
encryption service reads exists in LocalStack — the same call the
`just bootstrap-kms` script makes, sourced from the same helper.
"""

from __future__ import annotations

import pytest
from botocore.exceptions import ClientError
from cryptography.exceptions import InvalidTag

from app.services.encryption import (
    EncryptedCredential,
    decrypt_credential,
    encrypt_credential,
)
from app.services.kms_bootstrap import ensure_credential_kms_alias


@pytest.fixture(scope="session", autouse=True)
def _ensure_kms_alias() -> None:
    ensure_credential_kms_alias()


def test_round_trip_recovers_plaintext() -> None:
    secret = b"netsapiens-bearer-token-or-api-key-bytes"
    enc = encrypt_credential(secret)

    assert len(enc.iv) == 12
    assert enc.iv != b"\x00" * 12
    assert len(enc.auth_tag) == 16
    assert enc.auth_tag != b""
    assert enc.encrypted_dek != b""
    assert enc.encrypted_payload != b""

    assert decrypt_credential(enc) == secret


def test_each_encrypt_uses_fresh_iv_and_tag() -> None:
    secret = b"same-plaintext-twice"
    a = encrypt_credential(secret)
    b = encrypt_credential(secret)
    assert a.iv != b.iv
    assert a.encrypted_payload != b.encrypted_payload
    assert a.auth_tag != b.auth_tag
    # Both still decrypt to the same plaintext.
    assert decrypt_credential(a) == secret
    assert decrypt_credential(b) == secret


def _mutate_first_byte(field: bytes) -> bytes:
    return bytes([field[0] ^ 0x01]) + field[1:]


def test_tampered_payload_raises_invalid_tag() -> None:
    enc = encrypt_credential(b"secret")
    mutated = EncryptedCredential(
        encrypted_dek=enc.encrypted_dek,
        encrypted_payload=_mutate_first_byte(enc.encrypted_payload),
        iv=enc.iv,
        auth_tag=enc.auth_tag,
    )
    with pytest.raises(InvalidTag):
        decrypt_credential(mutated)


def test_tampered_auth_tag_raises_invalid_tag() -> None:
    enc = encrypt_credential(b"secret")
    mutated = EncryptedCredential(
        encrypted_dek=enc.encrypted_dek,
        encrypted_payload=enc.encrypted_payload,
        iv=enc.iv,
        auth_tag=_mutate_first_byte(enc.auth_tag),
    )
    with pytest.raises(InvalidTag):
        decrypt_credential(mutated)


def test_tampered_iv_raises_invalid_tag() -> None:
    enc = encrypt_credential(b"secret")
    mutated = EncryptedCredential(
        encrypted_dek=enc.encrypted_dek,
        encrypted_payload=enc.encrypted_payload,
        iv=_mutate_first_byte(enc.iv),
        auth_tag=enc.auth_tag,
    )
    with pytest.raises(InvalidTag):
        decrypt_credential(mutated)


def test_tampered_encrypted_dek_raises_unwrap_error() -> None:
    """DEK tampering is caught at the unwrap layer (before AES-GCM
    payload decryption).

    Exception class differs by wrap mode:
    - KMS path (settings.dev_kms_bypass=False): botocore ClientError
      from KMS Decrypt rejecting the tampered ciphertext blob.
    - DEV_KMS_BYPASS path (settings.dev_kms_bypass=True): cryptography
      InvalidTag from AES-GCM unwrap rejecting the tampered ciphertext.

    Both modes catch DEK tampering at the unwrap layer; only the
    exception class varies. Test accepts either to remain valid
    regardless of which wrap path is active in dev/CI.
    """
    enc = encrypt_credential(b"secret")
    mutated = EncryptedCredential(
        encrypted_dek=_mutate_first_byte(enc.encrypted_dek),
        encrypted_payload=enc.encrypted_payload,
        iv=enc.iv,
        auth_tag=enc.auth_tag,
    )
    with pytest.raises((ClientError, InvalidTag)):
        decrypt_credential(mutated)
