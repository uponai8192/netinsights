"""AES-256-GCM envelope encryption for tenant NetSapiens credentials.

Per ARCHITECTURE.md § 4.4: two-layer envelope. A fresh 256-bit data encryption
key (DEK) is generated per credential row, used to AES-GCM-encrypt the
credential payload, then wrapped by the KMS Customer Master Key (CMK). The
DB stores (wrapped DEK, ciphertext, IV, auth tag) as four BYTEA columns on
`platform_credentials`.

Tenant isolation is enforced at the SQLAlchemy session layer and the
credential-service layer (Phase 1.4b). This module sees opaque bytes only.
"""

from __future__ import annotations

import asyncio
import base64
import os
from dataclasses import dataclass

import boto3
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.config import settings
from app.services.kms_bootstrap import _boto3_kwargs

# AES-GCM constants. 96-bit IV and 128-bit tag are the NIST-recommended
# defaults the cryptography library expects.
_DEK_BITS = 256
_IV_BYTES = 12
_TAG_BYTES = 16
_DEK_BYTES = _DEK_BITS // 8

_kms_client = None  # lazy module-level singleton
_dev_kms_key_cache: bytes | None = None


def _get_kms_client():  # type: ignore[no-untyped-def]
    global _kms_client
    if _kms_client is None:
        _kms_client = boto3.client("kms", **_boto3_kwargs())
    return _kms_client


def _get_dev_kms_key() -> bytes:
    """Decode + cache the dev-bypass AES-256 key. Raises if missing/wrong size."""
    global _dev_kms_key_cache
    if _dev_kms_key_cache is not None:
        return _dev_kms_key_cache
    raw = settings.dev_kms_fixed_key
    if not raw:
        raise RuntimeError(
            "dev_kms_bypass=True requires dev_kms_fixed_key (base64-encoded 32 bytes)"
        )
    try:
        key = base64.b64decode(raw, validate=True)
    except Exception as exc:
        raise RuntimeError(f"dev_kms_fixed_key is not valid base64: {exc}") from exc
    if len(key) != _DEK_BYTES:
        raise RuntimeError(
            f"dev_kms_fixed_key must decode to exactly {_DEK_BYTES} bytes (AES-256); got {len(key)}"
        )
    _dev_kms_key_cache = key
    return key


def _wrap_dek(dek: bytes) -> bytes:
    """Wrap a DEK either via KMS (prod) or via the dev fixed key (bypass).

    Dev-bypass wrapping uses AES-GCM with a fresh 12-byte IV prepended to
    the ciphertext+tag, so decryption can recover the IV without metadata.
    """
    if settings.dev_kms_bypass:
        key = _get_dev_kms_key()
        wrap_iv = os.urandom(_IV_BYTES)
        wrapped = AESGCM(key).encrypt(wrap_iv, dek, associated_data=None)
        return wrap_iv + wrapped
    wrap = _get_kms_client().encrypt(KeyId=settings.kms_key_id, Plaintext=dek)
    return wrap["CiphertextBlob"]


def _unwrap_dek(encrypted_dek: bytes) -> bytes:
    """Unwrap a DEK via KMS (prod) or the dev fixed key (bypass)."""
    if settings.dev_kms_bypass:
        key = _get_dev_kms_key()
        wrap_iv = encrypted_dek[:_IV_BYTES]
        wrapped = encrypted_dek[_IV_BYTES:]
        return AESGCM(key).decrypt(wrap_iv, wrapped, associated_data=None)
    unwrap = _get_kms_client().decrypt(CiphertextBlob=encrypted_dek)
    return unwrap["Plaintext"]


async def _wrap_dek_async(dek: bytes) -> bytes:
    """Async-friendly wrapper: dev-bypass is sync, KMS goes via to_thread."""
    if settings.dev_kms_bypass:
        return _wrap_dek(dek)
    return await asyncio.to_thread(_wrap_dek, dek)


async def _unwrap_dek_async(encrypted_dek: bytes) -> bytes:
    """Async-friendly wrapper: dev-bypass is sync, KMS goes via to_thread."""
    if settings.dev_kms_bypass:
        return _unwrap_dek(encrypted_dek)
    return await asyncio.to_thread(_unwrap_dek, encrypted_dek)


@dataclass(frozen=True, slots=True)
class EncryptedCredential:
    """The four-field envelope mapping 1:1 onto platform_credentials columns."""

    encrypted_dek: bytes
    encrypted_payload: bytes
    iv: bytes
    auth_tag: bytes


def encrypt_credential(plaintext: bytes) -> EncryptedCredential:
    """Generate a fresh DEK, wrap it (KMS or dev-bypass), AES-GCM-encrypt the payload."""
    dek = AESGCM.generate_key(bit_length=_DEK_BITS)
    iv = os.urandom(_IV_BYTES)

    ct_with_tag = AESGCM(dek).encrypt(iv, plaintext, associated_data=None)
    encrypted_payload = ct_with_tag[:-_TAG_BYTES]
    auth_tag = ct_with_tag[-_TAG_BYTES:]

    encrypted_dek = _wrap_dek(dek)
    del dek  # drop the only Python reference

    return EncryptedCredential(
        encrypted_dek=encrypted_dek,
        encrypted_payload=encrypted_payload,
        iv=iv,
        auth_tag=auth_tag,
    )


def decrypt_credential(encrypted: EncryptedCredential) -> bytes:
    """Unwrap the DEK (KMS or dev-bypass), AES-GCM-decrypt the payload."""
    dek = _unwrap_dek(encrypted.encrypted_dek)
    try:
        ct_with_tag = encrypted.encrypted_payload + encrypted.auth_tag
        return AESGCM(dek).decrypt(encrypted.iv, ct_with_tag, associated_data=None)
    finally:
        del dek  # drop the only Python reference


# ----- Phase 2-iv: per-row shared-DEK envelope for multi-field rows -----------


@dataclass(frozen=True, slots=True)
class EncryptedField:
    """Per-field envelope produced by encrypt_row_fields.

    Three bytes blobs: AES-GCM ciphertext, 96-bit IV, 128-bit auth tag.
    The wrapping DEK is shared across all fields on the same row and
    returned separately by encrypt_row_fields.
    """

    encrypted: bytes
    iv: bytes
    auth_tag: bytes


async def encrypt_row_fields(
    plaintexts: dict[str, bytes | None],
) -> tuple[bytes, dict[str, EncryptedField]]:
    """Encrypt 0+ named fields under a single shared per-row DEK.

    Pattern: generate one DEK, KMS-wrap it once, then AES-GCM-encrypt
    each non-None plaintext under that DEK with a fresh IV. Callers
    write the returned encrypted_dek into the row's ``encrypted_dek``
    column and each envelope's three bytes into the matching
    ``{name}_encrypted`` / ``{name}_iv`` / ``{name}_auth_tag`` columns,
    plus ``{name}_present = True``.

    Empty plaintexts dict OR all values None → returns ``(b"", {})``
    with no KMS call and no DEK consumption. Callers in that case
    write ``encrypted_dek = NULL`` and all ``{name}_present = False``,
    upholding the Discipline 18 invariant.
    """
    present = {k: v for k, v in plaintexts.items() if v is not None}
    if not present:
        return b"", {}

    dek = AESGCM.generate_key(bit_length=_DEK_BITS)
    try:
        encrypted_dek: bytes = await _wrap_dek_async(dek)

        gcm = AESGCM(dek)
        envelopes: dict[str, EncryptedField] = {}
        for name, plaintext in present.items():
            iv = os.urandom(_IV_BYTES)
            ct_with_tag = gcm.encrypt(iv, plaintext, associated_data=None)
            envelopes[name] = EncryptedField(
                encrypted=ct_with_tag[:-_TAG_BYTES],
                iv=iv,
                auth_tag=ct_with_tag[-_TAG_BYTES:],
            )
        return encrypted_dek, envelopes
    finally:
        del dek  # drop the only Python reference


async def decrypt_row_fields(
    encrypted_dek: bytes,
    envelopes: dict[str, EncryptedField],
) -> dict[str, bytes]:
    """KMS-unwrap the DEK once, AES-GCM-decrypt each envelope under it.

    Empty envelopes dict → returns ``{}`` with no KMS call. If a field
    was absent from envelopes, it's absent from the output (not None —
    absent). Callers reading rows where ``{name}_present = False``
    should not include that name in the envelopes argument.
    """
    if not envelopes:
        return {}

    dek = await _unwrap_dek_async(encrypted_dek)
    try:
        gcm = AESGCM(dek)
        result: dict[str, bytes] = {}
        for name, env in envelopes.items():
            ct_with_tag = env.encrypted + env.auth_tag
            result[name] = gcm.decrypt(env.iv, ct_with_tag, associated_data=None)
        return result
    finally:
        del dek  # drop the only Python reference
