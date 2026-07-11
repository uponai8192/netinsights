"""Tenant-level settings: read + partial update.

Generic settings surface. Fields in `TenantSettingsSnapshot` are
auto-recognized by the partial-update validation — adding a setting
means: append a field, populate it in `_from_tenant`, add a column +
alembic migration.

Tenant context: every function assumes `current_tenant_id_var` is set
(the `require_role('tenant_user')` dependency upstream guarantees this).
Defensive RuntimeError on unset matches the Phase 1.4b create_credential
pattern — None here means a route is calling the service without auth,
which is a bug, not user input.

The `tenants` table does NOT use TenantMixin, so the auto-scoping
listener does not filter queries against it. This module enforces
tenant isolation explicitly via `WHERE Tenant.id == current_tenant_id_var`.

Encrypted fields (Phase 4-MVP, migration 023): ``smtp_password`` is
stored across four ``smtp_password_*`` columns using the
``encrypt_credential`` envelope. The snapshot exposes only
``smtp_password_set: bool`` so the value never leaves the worker /
service process unintentionally. Migration code that needs the
plaintext calls :func:`get_tenant_smtp_password`.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.tenant_context import current_tenant_id_var
from app.models.tenant import Tenant
from app.services import audit
from app.services.encryption import (
    EncryptedCredential,
    decrypt_credential,
    encrypt_credential,
)


@dataclass(frozen=True)
class TenantSettingsSnapshot:
    """All tenant-level settings, in one place.

    Adding a setting in a future phase: add the field here, populate it
    in `_from_tenant` below, and the field name is automatically
    recognized by the partial-update validation.

    ``smtp_password_set`` is a derived bool, not a raw setting — it
    flags whether the four ``smtp_password_*`` columns are populated.
    The plaintext value never appears in the snapshot.
    """

    default_user_password: str
    cloud_softphone_cid: str | None
    outbound_proxy_server: str | None
    smtp_from_address: str | None
    smtp_hostname: str | None
    smtp_port: str | None
    smtp_username: str | None
    smtp_password_set: bool


# All snapshot field names — but only the WRITABLE ones are valid in a
# PATCH body. ``smtp_password_set`` is read-only / derived; ``smtp_password``
# (without the _set suffix) is the WRITE-side virtual key the router maps to
# the four encrypted columns.
_WRITABLE_SETTINGS: frozenset[str] = frozenset(
    {
        "default_user_password",
        "cloud_softphone_cid",
        "outbound_proxy_server",
        "smtp_from_address",
        "smtp_hostname",
        "smtp_port",
        "smtp_username",
        "smtp_password",
    }
)

# default_user_password is the only field that cannot be set to NULL
# (the column is NOT NULL with a 'Welcome1' default). All Phase 4 fields
# are nullable — None clears them.
_NON_NULLABLE_SETTINGS: frozenset[str] = frozenset({"default_user_password"})


def _from_tenant(tenant: Tenant) -> TenantSettingsSnapshot:
    return TenantSettingsSnapshot(
        default_user_password=tenant.default_user_password,
        cloud_softphone_cid=tenant.cloud_softphone_cid,
        outbound_proxy_server=tenant.outbound_proxy_server,
        smtp_from_address=tenant.smtp_from_address,
        smtp_hostname=tenant.smtp_hostname,
        smtp_port=tenant.smtp_port,
        smtp_username=tenant.smtp_username,
        smtp_password_set=tenant.smtp_password_encrypted is not None,
    )


async def _load_current_tenant(session: AsyncSession) -> Tenant:
    tenant_id = current_tenant_id_var.get()
    if tenant_id is None:
        raise RuntimeError("tenant settings called without tenant context")
    tenant = await session.scalar(select(Tenant).where(Tenant.id == tenant_id))
    if tenant is None:
        raise RuntimeError(f"tenant {tenant_id} not found in DB")
    return tenant


def _apply_smtp_password(tenant: Tenant, plaintext: str | None) -> None:
    """Encrypt + store plaintext SMTP password (None clears all 4 columns)."""
    if plaintext is None or plaintext == "":
        tenant.smtp_password_encrypted_dek = None
        tenant.smtp_password_encrypted = None
        tenant.smtp_password_iv = None
        tenant.smtp_password_auth_tag = None
        return
    envelope = encrypt_credential(plaintext.encode("utf-8"))
    tenant.smtp_password_encrypted_dek = envelope.encrypted_dek
    tenant.smtp_password_encrypted = envelope.encrypted_payload
    tenant.smtp_password_iv = envelope.iv
    tenant.smtp_password_auth_tag = envelope.auth_tag


async def get_tenant_settings(session: AsyncSession) -> TenantSettingsSnapshot:
    """Read the current tenant's settings."""
    tenant = await _load_current_tenant(session)
    return _from_tenant(tenant)


async def get_tenant_smtp_password(session: AsyncSession) -> str | None:
    """Decrypt the current tenant's SMTP password.

    Returns None when no password is stored. Migration-side callers use
    this; the SettingsPage / router never reads it back to the user.
    """
    tenant = await _load_current_tenant(session)
    if tenant.smtp_password_encrypted is None:
        return None
    envelope = EncryptedCredential(
        encrypted_dek=tenant.smtp_password_encrypted_dek or b"",
        encrypted_payload=tenant.smtp_password_encrypted,
        iv=tenant.smtp_password_iv or b"",
        auth_tag=tenant.smtp_password_auth_tag or b"",
    )
    return decrypt_credential(envelope).decode("utf-8")


async def update_tenant_settings(
    session: AsyncSession,
    *,
    updates: dict[str, str | int | bool | None],
    actor_user_id: UUID,
    actor_role: str | None,
    ip: str | None,
    user_agent: str | None,
) -> TenantSettingsSnapshot:
    """Apply a partial update to the current tenant's settings.

    Raises ValueError on unknown field names or explicit-null values for
    non-nullable settings. The route layer translates ValueError to 422.

    A PATCH that produces no field changes (empty body, or all values
    matching current state) writes no audit row. ``smtp_password`` is a
    write-only field: incoming plaintext gets encrypted into the four
    ``smtp_password_*`` columns; the before/after audit snapshots
    record ``smtp_password_set`` (the bool), never the plaintext.
    """
    unknown = set(updates) - _WRITABLE_SETTINGS
    if unknown:
        raise ValueError(f"unknown settings: {sorted(unknown)!r}")

    null_violations = sorted(
        k for k, v in updates.items() if v is None and k in _NON_NULLABLE_SETTINGS
    )
    if null_violations:
        raise ValueError(f"settings cannot be set to null: {null_violations!r}")

    tenant = await _load_current_tenant(session)
    before = asdict(_from_tenant(tenant))

    for key, value in updates.items():
        if key == "smtp_password":
            _apply_smtp_password(tenant, value if value is None else str(value))
        else:
            setattr(tenant, key, value)
    await session.flush()

    after = asdict(_from_tenant(tenant))
    # Audit diff is computed against the snapshot (so smtp_password
    # contributes via smtp_password_set, never via plaintext).
    changed = sorted(k for k in before if before.get(k) != after.get(k))

    if changed:
        await audit.record(
            session,
            action="tenant_settings.updated",
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            tenant_id=tenant.id,
            target_type="tenant_settings",
            target_id=tenant.id,
            before=before,
            after=after,
            extra={"changed_fields": changed},
            ip=ip,
            user_agent=user_agent,
        )

    return _from_tenant(tenant)
