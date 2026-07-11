"""Phase 3-MVP Step 3 — tests for the domain writer.

Covers the create path and the config patch path. ``createdomain``
carries only domain/reseller/description, so write_domain PUTs the
captured *settable* domain config and re-reads to confirm convergence.
Caller-ID / area-code are inherit-only (not PUT-settable, probe-
confirmed) — surfaced via ``domain_manual_action_warning``, not
written. The destination client is a stateful fake.
"""

from __future__ import annotations

from uuid import uuid4

from app.engine.netsapiens.errors import NetSapiensNotFound
from app.models.preflight_domain import PreflightDomain
from app.services.migration._helpers import get_destination_id
from app.services.migration.domain import domain_manual_action_warning, write_domain
from tests.test_migration_helpers import _seed_run

_DEST = "abcrefrigeration.com.myvoip"


class _FakeDomainClient:
    """Stateful stand-in for ``NetSapiensClient``.

    GET returns the domain detail (404 until a POST when
    ``exists=False``); POST creates the domain; PUT mutates the detail,
    skipping ``ignore_fields`` to simulate a non-persisting field."""

    def __init__(
        self,
        *,
        exists: bool = True,
        current: dict | None = None,
        ignore_fields: set[str] | None = None,
    ) -> None:
        self.exists = exists
        self.state: dict = dict(current or {})
        self.ignore_fields = ignore_fields or set()
        self.calls: list[tuple[str, str]] = []
        self.put_bodies: list[dict] = []
        # 2026-06-01: also track POST bodies — the create path now
        # carries caller-id-* + area-code + email-send-* + voicemail-
        # transcription-enabled in the create POST (those fields are
        # PUT-no-op on the v2 API; they only land at create time).
        self.post_bodies: list[dict] = []

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        json_body: dict | None = None,
    ) -> dict:
        self.calls.append((method, path))
        if method == "POST":
            self.post_bodies.append(dict(json_body or {}))
            # Mirror the POST fields into state so the later GET-verify
            # reflects them (matches real platform behavior — fields
            # supplied at create are queryable immediately).
            for key, val in (json_body or {}).items():
                if key in ("synchronous", "domain", "reseller"):
                    continue
                if key in self.ignore_fields:
                    continue
                self.state[key] = val
            self.exists = True
            return {}
        if method == "PUT":
            self.put_bodies.append(dict(json_body or {}))
            for key, val in (json_body or {}).items():
                if key == "synchronous" or key in self.ignore_fields:
                    continue
                self.state[key] = val
            return {}
        if not self.exists:
            raise NetSapiensNotFound(f"GET {path} returned 404", status_code=404)
        return dict(self.state)


def _source_domain() -> PreflightDomain:
    return PreflightDomain(
        source_domain="abcrefrigeration.com",
        description="ABC Refrigeration",
        dial_policy="US and Canada",
        time_zone="US/Eastern",
        language_token="en_us",
        recording_configuration="no",
        is_stir_enabled="no",
        # Inherit-only — flagged via the warning, never written.
        caller_id_name="ABC Refrigeration",
        caller_id_number="6107606020",
        caller_id_number_emergency="6107606020",
        area_code=610,
        # Excluded-by-design — populated to prove they are NOT sent.
        limits_max_call_queues=0,
        email_send_from_address="no_reply@voicemail.my-voip.com",
        reseller="AxtelConsulting",
        raw_response={},
    )


def _drifted_dest() -> dict:
    """A destination domain on platform defaults — recording-config
    blank (drifted), caller-ID the ``[*]`` inherit sentinel."""
    return {
        "domain": _DEST,
        "description": "ABC Refrigeration",
        "dial-policy": "US and Canada",
        "time-zone": "US/Eastern",
        "language-token": "en_us",
        "recording-configuration": "",
        "is-stir-enabled": "no",
        "caller-id-name": "[*]",
    }


async def test_write_domain_creates_when_absent(db_session):
    tid, run_id = await _seed_run(db_session, slug=f"wd-c-{uuid4().hex[:6]}")
    client = _FakeDomainClient(exists=False)
    dest, action = await write_domain(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        source_domain=_source_domain(),
        destination_domain_name=_DEST,
        destination_client=client,
    )
    assert dest == _DEST
    assert action == "created"
    # GET(404) → POST → GET(poll) → PUT(config) → GET(verify).
    assert [m for m, _ in client.calls] == ["GET", "POST", "GET", "PUT", "GET"]
    assert client.state["recording-configuration"] == "no"
    # 2026-06-01: caller-id-* + area-code now sent at CREATE time
    # (v2 API silently drops them on subsequent PUTs — only the
    # initial POST plants them).
    create_body = client.post_bodies[0]
    assert create_body["caller-id-name"] == "ABC Refrigeration"
    assert create_body["caller-id-number"] == "6107606020"
    assert create_body["area-code"] == 610
    assert create_body["voicemail-transcription-enabled"] == "Deepgram"
    looked_up = await get_destination_id(db_session, run_id, "domain", "abcrefrigeration.com")
    assert looked_up == _DEST


async def test_write_domain_create_includes_smtp_and_proxy_when_provided(db_session):
    """2026-06-01: smtp_fields + preferred_server_location land in
    the CREATE POST too, not just the later PUT. NetSapiens v2 only
    accepts caller-id-* / area-code / email-send-* on create — once
    the domain exists they're PUT-no-op, so the create payload is
    the only place these definitively land."""
    tid, run_id = await _seed_run(db_session, slug=f"wd-c-extras-{uuid4().hex[:6]}")
    client = _FakeDomainClient(exists=False)
    smtp_fields = {
        "email-send-from-address": "no_reply@voicemail.my-voip.com",
        "email-send-smtp-hostname": "ssl://smtp.mailgun.org",
        "email-send-smtp-port": "465",
        "email-send-smtp-username": "no_reply@voicemail.my-voip.com",
        "email-send-smtp-password": "test-key",
    }
    await write_domain(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        source_domain=_source_domain(),
        destination_domain_name=_DEST,
        destination_client=client,
        smtp_fields=smtp_fields,
        preferred_server_location="MyVoip-1",
    )
    create_body = client.post_bodies[0]
    assert create_body["email-send-from-address"] == "no_reply@voicemail.my-voip.com"
    assert create_body["email-send-smtp-hostname"] == "ssl://smtp.mailgun.org"
    assert create_body["device-provisioning-registration-core-server"] == "MyVoip-1"


async def test_write_domain_patches_existing(db_session):
    tid, run_id = await _seed_run(db_session, slug=f"wd-p-{uuid4().hex[:6]}")
    client = _FakeDomainClient(exists=True, current=_drifted_dest())
    _, action = await write_domain(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        source_domain=_source_domain(),
        destination_domain_name=_DEST,
        destination_client=client,
    )
    assert action == "patched_exists"
    # GET(exists) → PUT(config) → GET(verify); no POST means no duplicate.
    assert [m for m, _ in client.calls] == ["GET", "PUT", "GET"]
    # The drifted settable field converged to source.
    assert client.state["recording-configuration"] == "no"
    # 2026-05-30: caller-ID moved back to _DOMAIN_FIELDS so source value
    # is now WRITTEN; the drifted "[*]" inherit sentinel converges to
    # the source's actual name.
    assert client.state["caller-id-name"] == "ABC Refrigeration"
    # Operator-policy override: voicemail-transcription = "Deepgram"
    # regardless of source (which had it unset / "no" / "google").
    assert client.state["voicemail-transcription-enabled"] == "Deepgram"


async def test_write_domain_warns_when_field_does_not_persist(db_session, capsys):
    """Drift downgraded from RuntimeError to emit_warning on 2026-05-30
    (same shape as the device writer's downgrade) so a single reseller-
    locked field doesn't bail the entire run. Operator reconciles
    warned fields from report.warnings."""
    tid, run_id = await _seed_run(db_session, slug=f"wd-u-{uuid4().hex[:6]}")
    # The destination API silently ignores recording-configuration.
    client = _FakeDomainClient(
        exists=True, current=_drifted_dest(), ignore_fields={"recording-configuration"}
    )
    _, action = await write_domain(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        source_domain=_source_domain(),
        destination_domain_name=_DEST,
        destination_client=client,
    )
    assert action == "patched_exists"  # run continues despite drift
    out = capsys.readouterr().out
    assert "recording-configuration" in out
    assert "MANUAL ACTION" in out
    assert "WARNING" in out


async def test_write_domain_idempotent_across_runs(db_session):
    tid1, run1 = await _seed_run(db_session, slug=f"wd-i1-{uuid4().hex[:6]}")
    client = _FakeDomainClient(exists=True, current=_drifted_dest())
    _, a1 = await write_domain(
        session=db_session,
        migration_run_id=run1,
        tenant_id=tid1,
        source_domain=_source_domain(),
        destination_domain_name=_DEST,
        destination_client=client,
    )
    state_after_run1 = dict(client.state)

    tid2, run2 = await _seed_run(db_session, slug=f"wd-i2-{uuid4().hex[:6]}")
    _, a2 = await write_domain(
        session=db_session,
        migration_run_id=run2,
        tenant_id=tid2,
        source_domain=_source_domain(),
        destination_domain_name=_DEST,
        destination_client=client,
    )
    assert a1 == a2 == "patched_exists"
    assert client.state == state_after_run1
    assert "POST" not in [m for m, _ in client.calls]


async def test_write_domain_payload_includes_caller_id_and_overrides(db_session):
    """2026-05-30 changes:
    - caller-id + area-code: moved BACK to _DOMAIN_FIELDS so they're
      written from source (was: in _API_UNSETTABLE_FIELDS, skipped)
    - voicemail-transcription-enabled: hard-coded to "Deepgram" via
      _DOMAIN_OVERRIDES (was: in _API_UNSETTABLE_FIELDS, skipped)
    - dial-policy: stays in _API_UNSETTABLE_FIELDS (Atlantech-locked)
    - mail-infra / limits / reseller / identity: still excluded
    """
    tid, run_id = await _seed_run(db_session, slug=f"wd-x-{uuid4().hex[:6]}")
    client = _FakeDomainClient(exists=True, current=_drifted_dest())
    await write_domain(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        source_domain=_source_domain(),
        destination_domain_name=_DEST,
        destination_client=client,
    )
    body = client.put_bodies[0]
    # Settable customer config IS sent.
    assert "recording-configuration" in body
    assert "time-zone" in body
    # Caller-ID + area-code now write-attempted from source.
    assert body["caller-id-name"] == "ABC Refrigeration"
    assert body["area-code"] == 610
    # voicemail-transcription-enabled forced to "Deepgram" regardless
    # of source value.
    assert body["voicemail-transcription-enabled"] == "Deepgram"
    # Still excluded.
    assert "dial-policy" not in body
    assert "limits-max-call-queues" not in body
    assert "email-send-from-address" not in body
    assert "reseller" not in body


async def test_write_domain_writes_preferred_server_location_when_provided(db_session):
    """Phase 4-MVP follow-up 2026-05-30: orchestrator passes the
    resolved tenant.outbound_proxy_server (or credential fallback)
    as preferred_server_location; domain writer puts it in the
    payload as the API's preferred-server-location field."""
    tid1, run1 = await _seed_run(db_session, slug=f"wd-psl1-{uuid4().hex[:6]}")
    client = _FakeDomainClient(exists=True, current=_drifted_dest())
    await write_domain(
        session=db_session,
        migration_run_id=run1,
        tenant_id=tid1,
        source_domain=_source_domain(),
        destination_domain_name=_DEST,
        destination_client=client,
        preferred_server_location="MyVoip-1",
    )
    assert client.put_bodies[0]["device-provisioning-registration-core-server"] == "MyVoip-1"


async def test_write_domain_omits_preferred_server_location_when_none(db_session):
    """Backward compat: tenants that haven't configured outbound_proxy
    _server (None) see no preferred-server-location field in the PUT
    payload — same domain behavior as before this commit."""
    tid, run_id = await _seed_run(db_session, slug=f"wd-psl-none-{uuid4().hex[:6]}")
    client = _FakeDomainClient(exists=True, current=_drifted_dest())
    await write_domain(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        source_domain=_source_domain(),
        destination_domain_name=_DEST,
        destination_client=client,
        preferred_server_location=None,
    )
    assert "device-provisioning-registration-core-server" not in client.put_bodies[0]


_SMTP_FIELDS_EXAMPLE = {
    "email-send-from-address": "no_reply@voicemail.my-voip.com",
    "email-send-smtp-hostname": "ssl://smtp.mailgun.org",
    "email-send-smtp-port": "465",
    "email-send-smtp-username": "no_reply@voicemail.my-voip.com",
    "email-send-smtp-password": "test-mailgun-key",
}


async def test_write_domain_applies_smtp_override_when_configured(db_session):
    """Live-surfaced 2026-05-28: operator's Mailgun applies to every
    destination domain. Phase 4-MVP (2026-05-29): the orchestrator
    resolves the effective SMTP config (tenant > env > None) and
    passes the dict in via ``smtp_fields``; the writer just applies it.
    Two PUTs total — base config patch + SMTP patch."""
    tid, run_id = await _seed_run(db_session, slug=f"wd-smtp-{uuid4().hex[:6]}")
    client = _FakeDomainClient(exists=True, current=_drifted_dest())
    await write_domain(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        source_domain=_source_domain(),
        destination_domain_name=_DEST,
        destination_client=client,
        smtp_fields=_SMTP_FIELDS_EXAMPLE,
    )
    assert len(client.put_bodies) == 2
    smtp_body = client.put_bodies[1]
    assert smtp_body["email-send-from-address"] == "no_reply@voicemail.my-voip.com"
    assert smtp_body["email-send-smtp-hostname"] == "ssl://smtp.mailgun.org"
    assert smtp_body["email-send-smtp-port"] == "465"
    assert smtp_body["email-send-smtp-username"] == "no_reply@voicemail.my-voip.com"
    assert smtp_body["email-send-smtp-password"] == "test-mailgun-key"


async def test_write_domain_skips_smtp_when_not_configured(db_session):
    """smtp_fields=None (default) → only the base config PUT fires.
    The destination reseller's mail config is preserved unchanged.
    Phase 4-MVP: None is what the orchestrator passes when neither
    the tenant nor the operator has configured SMTP."""
    tid, run_id = await _seed_run(db_session, slug=f"wd-nosmtp-{uuid4().hex[:6]}")
    client = _FakeDomainClient(exists=True, current=_drifted_dest())
    await write_domain(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        source_domain=_source_domain(),
        destination_domain_name=_DEST,
        destination_client=client,
        # smtp_fields omitted -> defaults to None -> no SMTP PUT
    )
    assert len(client.put_bodies) == 1
    base_body = client.put_bodies[0]
    assert "email-send-from-address" not in base_body
    assert "email-send-smtp-hostname" not in base_body


def test_domain_manual_action_warning_flags_dial_policy():
    """As of 2026-05-30 only dial-policy remains in
    _API_UNSETTABLE_FIELDS (caller-ID + area-code + voicemail-
    transcription moved out to write-attempt / hard-override). The
    helper now flags only dial-policy values that are likely to be
    reseller-locked at the destination."""
    warning = domain_manual_action_warning(_source_domain())
    assert warning is not None
    assert "dial-policy" in warning
    assert "MANUAL ACTION" in warning
    # caller-ID + area-code no longer appear — they're write-attempted.
    assert "caller-id-name" not in warning
    assert "area-code" not in warning
    # A domain with no dial-policy has nothing to flag.
    bare = PreflightDomain(source_domain="x.com", description="x", raw_response={})
    assert domain_manual_action_warning(bare) is None
