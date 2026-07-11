"""Credential service-layer tests.

Probe is monkeypatched at the import site (`app.services.credentials.probe_credential`)
so the service exercises its full code path — encrypt, persist, branch on
probe result, write audit — without touching the actual NetSapiens probe
primitive (which has its own dedicated tests).

KMS interactions are real (against LocalStack), via the autouse alias
fixture lifted from the Phase 1.4a encryption tests.
"""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text

from app.db.tenant_context import current_tenant_id_var
from app.models.audit_log import AuditLog
from app.models.platform_credential import PlatformCredential
from app.services import credentials as credentials_service
from app.services.kms_bootstrap import ensure_credential_kms_alias
from app.services.netsapiens_probe import ProbeResult


@pytest.fixture(scope="session", autouse=True)
def _ensure_kms_alias() -> None:
    ensure_credential_kms_alias()


async def _seed_tenant(db_session, slug: str) -> UUID:
    tid = uuid4()
    await db_session.execute(
        text("INSERT INTO tenants (id, name, slug) VALUES (:id, :name, :slug)"),
        {"id": tid, "name": slug.title(), "slug": slug},
    )
    return tid


async def _seed_tenant_user(db_session, tenant_id: UUID) -> UUID:
    uid = uuid4()
    await db_session.execute(
        text(
            """
            INSERT INTO users (id, external_id, email, name, role, tenant_id)
            VALUES (:id, :ext, :email, :name, 'tenant_user', :tid)
            """
        ),
        {
            "id": uid,
            "ext": f"auth0|{uuid4().hex}",
            "email": f"{uuid4().hex[:8]}@example.com",
            "name": "Tenant User",
            "tid": tenant_id,
        },
    )
    return uid


def _ok_probe() -> ProbeResult:
    return ProbeResult(success=True, error=None, latency_ms=42, http_status=200)


def _fail_probe(error: str = "401 Unauthorized — check credentials") -> ProbeResult:
    return ProbeResult(success=False, error=error, latency_ms=10, http_status=401)


def _set_probe(monkeypatch: pytest.MonkeyPatch, result: ProbeResult) -> None:
    async def stub(**_kwargs):
        return result

    monkeypatch.setattr("app.services.credentials.probe_credential", stub)


# ----- create -----------------------------------------------------------------


async def test_create_happy_path(db_session, monkeypatch):
    tid = await _seed_tenant(db_session, slug=f"create-ok-{uuid4().hex[:6]}")
    current_tenant_id_var.set(tid)
    uid = await _seed_tenant_user(db_session, tid)
    _set_probe(monkeypatch, _ok_probe())

    row, probe = await credentials_service.create_credential(
        db_session,
        label="prod",
        role="source",
        base_url="https://portal.example.com",
        auth_method="api_key",
        secret_payload='{"api_key": "abc"}',
        created_by_user_id=uid,
        actor_role="tenant_user",
        ip="127.0.0.1",
        user_agent="pytest",
    )

    assert probe.success is True
    assert row.last_validated_at is not None
    assert row.last_validation_error is None
    assert row.encrypted_dek != b"" and row.encrypted_payload != b""
    assert len(row.iv) == 12 and len(row.auth_tag) == 16

    audit_rows = list(
        await db_session.scalars(select(AuditLog).where(AuditLog.target_id == row.id))
    )
    actions = {a.action for a in audit_rows}
    assert actions == {"credential.created", "credential.probe_succeeded"}
    created = next(a for a in audit_rows if a.action == "credential.created")
    for blob_key in ("encrypted_dek", "encrypted_payload", "iv", "auth_tag"):
        assert blob_key not in (created.after_value or {})
        assert blob_key not in (created.before_value or {})


async def test_create_probe_failure_still_persists(db_session, monkeypatch):
    tid = await _seed_tenant(db_session, slug=f"create-fail-{uuid4().hex[:6]}")
    current_tenant_id_var.set(tid)
    uid = await _seed_tenant_user(db_session, tid)
    _set_probe(monkeypatch, _fail_probe("401 Unauthorized — check credentials"))

    row, probe = await credentials_service.create_credential(
        db_session,
        label="prod",
        role="destination",
        base_url="https://portal.example.com",
        auth_method="api_key",
        secret_payload='{"api_key": "wrong"}',
        created_by_user_id=uid,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )

    assert probe.success is False
    assert row.last_validated_at is None
    assert row.last_validation_error == "401 Unauthorized — check credentials"
    # Row persisted regardless of probe outcome.
    fetched = await db_session.scalar(
        select(PlatformCredential).where(PlatformCredential.id == row.id)
    )
    assert fetched is not None

    audit_rows = list(
        await db_session.scalars(select(AuditLog).where(AuditLog.target_id == row.id))
    )
    actions = {a.action for a in audit_rows}
    assert actions == {"credential.created", "credential.probe_failed"}


# ----- update -----------------------------------------------------------------


async def test_update_happy_path_label_and_base_url(db_session, monkeypatch):
    """Label + base_url change. base_url change forces re-probe."""
    tid = await _seed_tenant(db_session, slug=f"update-ok-{uuid4().hex[:6]}")
    current_tenant_id_var.set(tid)
    uid = await _seed_tenant_user(db_session, tid)
    _set_probe(monkeypatch, _ok_probe())
    row, _ = await credentials_service.create_credential(
        db_session,
        label="old-label",
        role="destination",
        base_url="https://portal.uc.atlantech.net",
        auth_method="api_key",
        secret_payload='{"api_key": "abc"}',
        created_by_user_id=uid,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    original_encrypted_payload = bytes(row.encrypted_payload)

    result = await credentials_service.update_credential(
        db_session,
        credential_id=row.id,
        label="new-label",
        base_url="https://core1-rkv.uc.atlantech.net",
        actor_user_id=uid,
        actor_role="tenant_user",
        ip="127.0.0.1",
        user_agent="pytest",
    )
    assert result is not None
    updated, probe = result
    assert updated.label == "new-label"
    assert updated.base_url == "https://core1-rkv.uc.atlantech.net"
    # Secret blobs untouched — only label + URL changed.
    assert bytes(updated.encrypted_payload) == original_encrypted_payload
    # Probe ran because base_url changed.
    assert probe is not None and probe.success is True
    assert updated.last_validation_error is None

    audit_rows = list(
        await db_session.scalars(select(AuditLog).where(AuditLog.target_id == row.id))
    )
    update_audit = next(a for a in audit_rows if a.action == "credential.updated")
    changed = (update_audit.audit_metadata or {}).get("changed_fields", [])
    assert "label" in changed
    assert "base_url" in changed
    # Audit must not echo any encrypted blob.
    for blob_key in ("encrypted_dek", "encrypted_payload", "iv", "auth_tag"):
        assert blob_key not in (update_audit.after_value or {})


async def test_update_metadata_only_skips_probe(db_session, monkeypatch):
    """Label-only change must not re-probe (no connectivity change)."""
    tid = await _seed_tenant(db_session, slug=f"update-meta-{uuid4().hex[:6]}")
    current_tenant_id_var.set(tid)
    uid = await _seed_tenant_user(db_session, tid)
    _set_probe(monkeypatch, _ok_probe())
    row, _ = await credentials_service.create_credential(
        db_session,
        label="old",
        role="source",
        base_url="https://portal.example.com",
        auth_method="api_key",
        secret_payload='{"api_key": "abc"}',
        created_by_user_id=uid,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )

    # Stub the probe to RAISE — if metadata-only update calls it, the test fails.
    def _boom(**_kwargs):
        raise AssertionError("probe should not run for metadata-only updates")

    monkeypatch.setattr("app.services.credentials.probe_credential", _boom)

    result = await credentials_service.update_credential(
        db_session,
        credential_id=row.id,
        label="renamed",
        actor_user_id=uid,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    assert result is not None
    updated, probe = result
    assert updated.label == "renamed"
    assert probe is None


async def test_update_secret_rotation_reprobes_and_replaces_blobs(db_session, monkeypatch):
    """Rotating the secret re-encrypts the blobs AND re-probes the new combo."""
    tid = await _seed_tenant(db_session, slug=f"update-rotate-{uuid4().hex[:6]}")
    current_tenant_id_var.set(tid)
    uid = await _seed_tenant_user(db_session, tid)
    _set_probe(monkeypatch, _ok_probe())
    row, _ = await credentials_service.create_credential(
        db_session,
        label="ats",
        role="destination",
        base_url="https://portal.example.com",
        auth_method="api_key",
        secret_payload='{"api_key": "old-key"}',
        created_by_user_id=uid,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    original_payload = bytes(row.encrypted_payload)

    result = await credentials_service.update_credential(
        db_session,
        credential_id=row.id,
        secret_payload='{"api_key": "rotated-key"}',
        actor_user_id=uid,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    assert result is not None
    updated, probe = result
    assert bytes(updated.encrypted_payload) != original_payload
    assert probe is not None and probe.success is True


async def test_update_probe_failure_nulls_last_validated_at(db_session, monkeypatch):
    """A base_url change that fails probe must NULL last_validated_at —
    the new (base_url, secret) combination has never worked."""
    tid = await _seed_tenant(db_session, slug=f"update-fail-{uuid4().hex[:6]}")
    current_tenant_id_var.set(tid)
    uid = await _seed_tenant_user(db_session, tid)
    _set_probe(monkeypatch, _ok_probe())
    row, _ = await credentials_service.create_credential(
        db_session,
        label="x",
        role="destination",
        base_url="https://portal.example.com",
        auth_method="api_key",
        secret_payload='{"api_key": "abc"}',
        created_by_user_id=uid,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    assert row.last_validated_at is not None

    _set_probe(monkeypatch, _fail_probe("connection refused"))
    result = await credentials_service.update_credential(
        db_session,
        credential_id=row.id,
        base_url="https://broken.example.com",
        actor_user_id=uid,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    assert result is not None
    updated, probe = result
    assert probe is not None and probe.success is False
    assert updated.last_validated_at is None
    assert updated.last_validation_error == "connection refused"


async def test_update_returns_none_for_missing(db_session):
    """Update on a non-existent credential returns None (404 at route)."""
    tid = await _seed_tenant(db_session, slug=f"update-miss-{uuid4().hex[:6]}")
    current_tenant_id_var.set(tid)
    result = await credentials_service.update_credential(
        db_session,
        credential_id=uuid4(),
        label="new",
        actor_user_id=uuid4(),
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    assert result is None


async def test_update_rejects_empty_secret_payload(db_session, monkeypatch):
    """Clearing the secret would soft-brick the credential — reject."""
    tid = await _seed_tenant(db_session, slug=f"update-empty-{uuid4().hex[:6]}")
    current_tenant_id_var.set(tid)
    uid = await _seed_tenant_user(db_session, tid)
    _set_probe(monkeypatch, _ok_probe())
    row, _ = await credentials_service.create_credential(
        db_session,
        label="x",
        role="source",
        base_url="https://portal.example.com",
        auth_method="api_key",
        secret_payload='{"api_key": "abc"}',
        created_by_user_id=uid,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    with pytest.raises(ValueError, match="secret_payload cannot be cleared"):
        await credentials_service.update_credential(
            db_session,
            credential_id=row.id,
            secret_payload="",
            actor_user_id=uid,
            actor_role="tenant_user",
            ip=None,
            user_agent=None,
        )


# ----- list -------------------------------------------------------------------


async def test_list_credentials_returns_only_non_deleted(db_session, monkeypatch):
    tid = await _seed_tenant(db_session, slug=f"list-{uuid4().hex[:6]}")
    current_tenant_id_var.set(tid)
    uid = await _seed_tenant_user(db_session, tid)
    _set_probe(monkeypatch, _ok_probe())

    rows: list[PlatformCredential] = []
    for i in range(3):
        r, _ = await credentials_service.create_credential(
            db_session,
            label=f"cred-{i}",
            role="source",
            base_url="https://portal.example.com",
            auth_method="api_key",
            secret_payload='{"api_key": "k"}',
            created_by_user_id=uid,
            actor_role="tenant_user",
            ip=None,
            user_agent=None,
        )
        rows.append(r)

    # Soft-delete one.
    await credentials_service.delete_credential(
        db_session,
        rows[1].id,
        deleted_by_user_id=uid,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )

    listed = await credentials_service.list_credentials(db_session)
    ids = {r.id for r in listed}
    assert ids == {rows[0].id, rows[2].id}


async def test_list_credentials_cross_tenant_isolation(db_session, monkeypatch):
    tid_a = await _seed_tenant(db_session, slug=f"isolate-a-{uuid4().hex[:6]}")
    tid_b = await _seed_tenant(db_session, slug=f"isolate-b-{uuid4().hex[:6]}")

    current_tenant_id_var.set(tid_a)
    uid_a = await _seed_tenant_user(db_session, tid_a)
    _set_probe(monkeypatch, _ok_probe())
    await credentials_service.create_credential(
        db_session,
        label="A's cred",
        role="source",
        base_url="https://a.example.com",
        auth_method="api_key",
        secret_payload='{"api_key": "k"}',
        created_by_user_id=uid_a,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )

    # Switch to tenant B and list — must be empty.
    current_tenant_id_var.set(tid_b)
    listed_b = await credentials_service.list_credentials(db_session)
    assert listed_b == []


# ----- get --------------------------------------------------------------------


async def test_get_credential_returns_none_for_soft_deleted(db_session, monkeypatch):
    tid = await _seed_tenant(db_session, slug=f"get-deleted-{uuid4().hex[:6]}")
    current_tenant_id_var.set(tid)
    uid = await _seed_tenant_user(db_session, tid)
    _set_probe(monkeypatch, _ok_probe())

    row, _ = await credentials_service.create_credential(
        db_session,
        label="will-die",
        role="source",
        base_url="https://x.example.com",
        auth_method="api_key",
        secret_payload='{"api_key": "k"}',
        created_by_user_id=uid,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    await credentials_service.delete_credential(
        db_session,
        row.id,
        deleted_by_user_id=uid,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )

    fetched = await credentials_service.get_credential(db_session, row.id)
    assert fetched is None


async def test_get_credential_cross_tenant_returns_none(db_session, monkeypatch):
    tid_a = await _seed_tenant(db_session, slug=f"get-iso-a-{uuid4().hex[:6]}")
    tid_b = await _seed_tenant(db_session, slug=f"get-iso-b-{uuid4().hex[:6]}")

    current_tenant_id_var.set(tid_a)
    uid_a = await _seed_tenant_user(db_session, tid_a)
    _set_probe(monkeypatch, _ok_probe())
    row, _ = await credentials_service.create_credential(
        db_session,
        label="A's",
        role="source",
        base_url="https://a.example.com",
        auth_method="api_key",
        secret_payload='{"api_key": "k"}',
        created_by_user_id=uid_a,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )

    current_tenant_id_var.set(tid_b)
    assert await credentials_service.get_credential(db_session, row.id) is None


# ----- delete -----------------------------------------------------------------


async def test_delete_credential_zeros_blobs(db_session, monkeypatch):
    tid = await _seed_tenant(db_session, slug=f"del-zero-{uuid4().hex[:6]}")
    current_tenant_id_var.set(tid)
    uid = await _seed_tenant_user(db_session, tid)
    _set_probe(monkeypatch, _ok_probe())

    row, _ = await credentials_service.create_credential(
        db_session,
        label="zeromeplease",
        role="source",
        base_url="https://x.example.com",
        auth_method="api_key",
        secret_payload='{"api_key": "k"}',
        created_by_user_id=uid,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )

    ok = await credentials_service.delete_credential(
        db_session,
        row.id,
        deleted_by_user_id=uid,
        actor_role="tenant_user",
        ip="127.0.0.1",
        user_agent="pytest",
    )
    assert ok is True

    # Raw query bypassing the deleted_at filter to inspect the tombstone.
    result = await db_session.execute(
        text(
            "SELECT encrypted_dek, encrypted_payload, iv, auth_tag, deleted_at "
            "FROM platform_credentials WHERE id = :id"
        ),
        {"id": row.id},
    )
    rec = result.one()
    assert bytes(rec.encrypted_dek) == b""
    assert bytes(rec.encrypted_payload) == b""
    assert bytes(rec.iv) == b""
    assert bytes(rec.auth_tag) == b""
    assert rec.deleted_at is not None

    audit_rows = list(
        await db_session.scalars(
            select(AuditLog).where(
                AuditLog.target_id == row.id,
                AuditLog.action == "credential.deleted",
            )
        )
    )
    assert len(audit_rows) == 1
    deleted_event = audit_rows[0]
    # Before-value never carries the encryption blobs.
    for blob_key in ("encrypted_dek", "encrypted_payload", "iv", "auth_tag"):
        assert blob_key not in (deleted_event.before_value or {})


async def test_delete_credential_idempotent_returns_false(db_session, monkeypatch):
    tid = await _seed_tenant(db_session, slug=f"del-twice-{uuid4().hex[:6]}")
    current_tenant_id_var.set(tid)
    uid = await _seed_tenant_user(db_session, tid)
    _set_probe(monkeypatch, _ok_probe())

    row, _ = await credentials_service.create_credential(
        db_session,
        label="twice",
        role="source",
        base_url="https://x.example.com",
        auth_method="api_key",
        secret_payload='{"api_key": "k"}',
        created_by_user_id=uid,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )

    assert (
        await credentials_service.delete_credential(
            db_session,
            row.id,
            deleted_by_user_id=uid,
            actor_role="tenant_user",
            ip=None,
            user_agent=None,
        )
        is True
    )
    assert (
        await credentials_service.delete_credential(
            db_session,
            row.id,
            deleted_by_user_id=uid,
            actor_role="tenant_user",
            ip=None,
            user_agent=None,
        )
        is False
    )

    # Only one credential.deleted audit row should exist.
    audit_rows = list(
        await db_session.scalars(
            select(AuditLog).where(
                AuditLog.target_id == row.id,
                AuditLog.action == "credential.deleted",
            )
        )
    )
    assert len(audit_rows) == 1


# ----- reprobe ----------------------------------------------------------------


async def test_reprobe_happy_path_decrypts_then_probes(db_session, monkeypatch):
    tid = await _seed_tenant(db_session, slug=f"reprobe-{uuid4().hex[:6]}")
    current_tenant_id_var.set(tid)
    uid = await _seed_tenant_user(db_session, tid)
    _set_probe(monkeypatch, _ok_probe())

    row, _ = await credentials_service.create_credential(
        db_session,
        label="reprobe-me",
        role="source",
        base_url="https://x.example.com",
        auth_method="api_key",
        secret_payload='{"api_key": "alive"}',
        created_by_user_id=uid,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    first_validated_at = row.last_validated_at
    assert first_validated_at is not None

    _set_probe(monkeypatch, _ok_probe())
    result = await credentials_service.reprobe_credential(
        db_session,
        row.id,
        actor_user_id=uid,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    assert result is not None
    new_row, probe = result
    assert probe.success is True
    assert new_row.last_validated_at is not None
    assert new_row.last_validated_at >= first_validated_at
    assert new_row.last_validation_error is None


async def test_reprobe_failure_preserves_last_validated_at(db_session, monkeypatch):
    """Per the docstring's state-table: failed reprobe leaves last_validated_at
    intact (last-known-good timestamp) and only updates last_validation_error.
    """
    tid = await _seed_tenant(db_session, slug=f"reprobe-fail-{uuid4().hex[:6]}")
    current_tenant_id_var.set(tid)
    uid = await _seed_tenant_user(db_session, tid)
    _set_probe(monkeypatch, _ok_probe())

    row, _ = await credentials_service.create_credential(
        db_session,
        label="break-me",
        role="source",
        base_url="https://x.example.com",
        auth_method="api_key",
        secret_payload='{"api_key": "alive"}',
        created_by_user_id=uid,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    known_good_at = row.last_validated_at
    assert known_good_at is not None

    _set_probe(monkeypatch, _fail_probe("401 Unauthorized — check credentials"))
    result = await credentials_service.reprobe_credential(
        db_session,
        row.id,
        actor_user_id=uid,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    assert result is not None
    new_row, probe = result
    assert probe.success is False
    # Last-known-good preserved.
    assert new_row.last_validated_at == known_good_at
    # Current state expressed via last_validation_error.
    assert new_row.last_validation_error == "401 Unauthorized — check credentials"


async def test_reprobe_returns_none_for_missing(db_session):
    tid = await _seed_tenant(db_session, slug=f"reprobe-miss-{uuid4().hex[:6]}")
    current_tenant_id_var.set(tid)
    result = await credentials_service.reprobe_credential(
        db_session,
        uuid4(),
        actor_user_id=uuid4(),
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )
    assert result is None


async def test_reprobe_cross_tenant_returns_none(db_session, monkeypatch):
    tid_a = await _seed_tenant(db_session, slug=f"reprobe-iso-a-{uuid4().hex[:6]}")
    tid_b = await _seed_tenant(db_session, slug=f"reprobe-iso-b-{uuid4().hex[:6]}")

    current_tenant_id_var.set(tid_a)
    uid_a = await _seed_tenant_user(db_session, tid_a)
    _set_probe(monkeypatch, _ok_probe())
    row, _ = await credentials_service.create_credential(
        db_session,
        label="A's",
        role="source",
        base_url="https://a.example.com",
        auth_method="api_key",
        secret_payload='{"api_key": "k"}',
        created_by_user_id=uid_a,
        actor_role="tenant_user",
        ip=None,
        user_agent=None,
    )

    current_tenant_id_var.set(tid_b)
    assert (
        await credentials_service.reprobe_credential(
            db_session,
            row.id,
            actor_user_id=uuid4(),
            actor_role="tenant_user",
            ip=None,
            user_agent=None,
        )
        is None
    )
