"""Shared KMS CMK + alias bootstrap.

Single source of truth for "ensure the credential-encryption alias resolves to
a key." Imported by both `scripts/bootstrap_kms.py` (CLI / just recipe) and the
encryption-service test fixture so the alias-create logic exists in exactly one
place.

The application reads `settings.kms_key_id` (an alias like
`alias/netsapiens-migration-tool/credentials`) and passes it verbatim as
`KeyId` to KMS Encrypt/Decrypt. The underlying UUID is an implementation
detail callers may print or ignore.
"""

from __future__ import annotations

import boto3
from botocore.exceptions import ClientError

from app.config import settings


def _kms_client():  # type: ignore[no-untyped-def]
    """Build a fresh KMS client from current settings.

    Not memoized: callers of this helper are bootstrap paths (CLI script,
    test fixture) that run rarely. The application's encryption service
    keeps its own module-level client; this one stays separate so test
    fixtures don't leak into production code paths.
    """
    return boto3.client("kms", **_boto3_kwargs())


def _boto3_kwargs() -> dict[str, str]:
    """Assemble boto3 client kwargs from settings.

    The Settings.aws_access_key_id / aws_secret_access_key fields look like
    dead code at first glance — boto3 normally reads AWS_ACCESS_KEY_ID and
    AWS_SECRET_ACCESS_KEY from os.environ on its own. They are not dead.
    pydantic-settings reads `.env` into the Settings object but does NOT
    propagate to os.environ, so in dev (where credentials live in `.env`)
    boto3 cannot pick them up implicitly — we have to pass them through.

    In prod, both fields are None: AWS_ENDPOINT_URL is unset, no key/secret
    env vars are set, and boto3 falls back through its credential chain to
    the Fargate task role (IMDSv2). Passing None as `aws_access_key_id`
    breaks that fallback, so we strip None kwargs entirely.
    """
    kwargs: dict[str, str] = {"region_name": settings.aws_default_region}
    if settings.aws_endpoint_url is not None:
        kwargs["endpoint_url"] = settings.aws_endpoint_url
    if settings.aws_access_key_id is not None:
        kwargs["aws_access_key_id"] = settings.aws_access_key_id
    if settings.aws_secret_access_key is not None:
        kwargs["aws_secret_access_key"] = settings.aws_secret_access_key
    return kwargs


def ensure_credential_kms_alias() -> tuple[str, bool]:
    """Idempotently ensure the credential-encryption CMK and alias exist.

    Reads alias from `settings.kms_key_id`. If the alias resolves to a key,
    no-ops and returns the existing key ID. If the alias is unresolved,
    creates a fresh symmetric ENCRYPT_DECRYPT key and binds the alias to it.

    Returns: (key_id, created) where created is True if the alias was bound
    to a freshly created key during this call, False if it already resolved.
    """
    alias = settings.kms_key_id
    if not alias.startswith("alias/"):
        raise ValueError(
            f"settings.kms_key_id must be a KMS alias (start with 'alias/'); got {alias!r}"
        )

    client = _kms_client()

    try:
        existing = client.describe_key(KeyId=alias)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") != "NotFoundException":
            raise
    else:
        return existing["KeyMetadata"]["KeyId"], False

    new_key = client.create_key(
        Description="NetSapiens Migration Tool — credential envelope encryption",
        KeyUsage="ENCRYPT_DECRYPT",
    )
    key_id = new_key["KeyMetadata"]["KeyId"]
    client.create_alias(AliasName=alias, TargetKeyId=key_id)
    return key_id, True
