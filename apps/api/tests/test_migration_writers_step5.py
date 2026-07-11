"""Phase 3-MVP Step 5 — tests for the device + answer_rule writers.

Device tests cover the create path with proactive ghost cleanup
(``<ext>c`` is deleted before the rename POST to ``<ext>``), the 409
safety-net retry path, and the config patch + re-read verification.
The operator-policy overrides (``device-provisioning-line=1``,
``device-push-enabled='no'``) are baked into every payload regardless
of source value. Source ORM rows are transient (never flushed) — the
writers read attributes directly and only ``record_mapping`` touches
the DB.
"""

from __future__ import annotations

from uuid import uuid4

from app.engine.netsapiens.errors import NetSapiensError, NetSapiensNotFound
from app.models.preflight_user_answer_rule import PreflightUserAnswerRule
from app.models.preflight_user_device import PreflightUserDevice
from app.services.migration._helpers import get_destination_id
from app.services.migration.answer_rule import write_answer_rule
from app.services.migration.device import device_skip_warning, write_device
from tests.test_migration_helpers import _seed_run

_DEST = "abcrefrigeration.com.myvoip"


class _FakeClient:
    """Fake NetSapiensClient — GET returns an empty list (no match),
    POST returns an empty JSON object."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        json_body: dict | None = None,
    ):
        self.calls.append((method, path))
        return {} if method == "POST" else []


class _DeviceFakeClient:
    """Stateful device-writer fake.

    GET returns the device detail (404 until a POST when
    ``exists=False``); POST creates it (409 on the first POST when
    ``post_409_first`` — the ghost case); DELETE removes it; PUT mutates
    the detail, skipping ``ignore_fields`` to simulate a non-persisting
    field."""

    def __init__(
        self,
        *,
        exists: bool = False,
        current: dict | None = None,
        ignore_fields: set[str] | None = None,
        post_409_first: bool = False,
    ) -> None:
        self.exists = exists
        self.state: dict = dict(current or {})
        self.ignore_fields = ignore_fields or set()
        self.post_409_first = post_409_first
        self._posts = 0
        self.calls: list[tuple[str, str]] = []
        self.put_bodies: list[dict] = []

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        json_body: dict | None = None,
    ):
        self.calls.append((method, path))
        if method == "GET":
            if not self.exists:
                raise NetSapiensNotFound(f"GET {path} returned 404", status_code=404)
            return dict(self.state)
        if method == "DELETE":
            self.exists = False
            self.state = {}
            return {"code": 202}
        if method == "POST":
            self._posts += 1
            if self.post_409_first and self._posts == 1:
                raise NetSapiensError("Device already exists", status_code=409)
            self.exists = True
            for key, val in (json_body or {}).items():
                if key not in ("synchronous", "device"):
                    self.state[key] = val
            return {}
        if method == "PUT":
            self.put_bodies.append(dict(json_body or {}))
            for key, val in (json_body or {}).items():
                if key == "synchronous" or key in self.ignore_fields:
                    continue
                self.state[key] = val
            return {}
        return {}


async def _fake_decrypt(device):
    return "test-password"


def _device() -> PreflightUserDevice:
    return PreflightUserDevice(
        source_domain="abcrefrigeration.com",
        source_user_ext="221",
        device="221c",
        classify_endpoint_type="physical_phone_active",
        is_destination_writable=True,
        device_provisioning_mac_address="249ad880eb05",
        device_models_model="Yealink SIP-T54W",
        device_provisioning_line=2,
        device_provisioning_sip_transport_protocol="udp",
        device_srtp_enabled="no",
        caller_id_number_emergency="6107606020",
        device_level_call_recording_enabled="no",
        device_push_enabled="no",
        device_force_notify_new_voicemails_enabled="no",
        raw_response={},
    )


def _drifted_dest_device() -> dict:
    """An existing destination device (renamed to ``221``) whose
    device-level emergency caller-ID has drifted to the [*] inherit
    sentinel, and whose line + push values match what the operator
    overrides set them to (the verify only checks fields we send)."""
    return {
        "device": "221",
        "device-provisioning-mac-address": "249ad880eb05",
        "device-models-model": "Yealink SIP-T54W",
        "device-provisioning-line": 1,
        "device-provisioning-sip-transport-protocol": "udp",
        "device-srtp-enabled": "no",
        "caller-id-number-emergency": "[*]",
        "device-push-enabled": "no",
    }


async def test_write_device_clean_create_renames_to_bare_ext(db_session, monkeypatch):
    """Source device ``221c`` is created on dest as ``221`` (rename),
    after proactively DELETEing the auto-provisioned ghost ``221c``."""
    monkeypatch.setattr("app.services.migration.device._decrypt_sip_password", _fake_decrypt)
    tid, run_id = await _seed_run(db_session, slug=f"s5d-{uuid4().hex[:6]}")
    client = _DeviceFakeClient(exists=False)
    dest_id, action = await write_device(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        dest_domain=_DEST,
        device=_device(),
        destination_client=client,
    )
    assert action == "created"
    assert dest_id == "221"  # renamed from source's "221c"
    # GET(target 221, 404) → DELETE(stale 221c ghost) → POST(create 221)
    # → GET(poll_until_queryable D7 forced-sync) → PUT(config) → GET(verify).
    assert [m for m, _ in client.calls] == ["GET", "DELETE", "POST", "GET", "PUT", "GET"]
    # Path on the DELETE points at the stale ghost name, not the target.
    delete_path = next(p for m, p in client.calls if m == "DELETE")
    assert delete_path.endswith("/devices/221c")
    # POST creates at the renamed path.
    post_path = next(p for m, p in client.calls if m == "POST")
    assert post_path.endswith("/users/221/devices")
    assert client.state["caller-id-number-emergency"] == "6107606020"
    # Mapping records source -> dest (source name preserved).
    assert await get_destination_id(db_session, run_id, "device", "221c") == "221"


async def test_write_device_respects_orchestrator_supplied_dest_name(db_session, monkeypatch):
    """When the orchestrator passes an explicit dest_name (because this
    user has a sibling device that already took the bare ext slot),
    the writer uses that name on the destination instead of the bare
    rename. Live-surfaced on Atlantech myvoip 2026-05-25 where user
    202 had three captured devices — all naively renamed to bare '202'
    and silently overwrote each other. The orchestrator now passes
    per-user-disambiguated names; this test pins the writer's
    contract that an explicit dest_name wins."""
    monkeypatch.setattr("app.services.migration.device._decrypt_sip_password", _fake_decrypt)
    tid, run_id = await _seed_run(db_session, slug=f"s5dn-{uuid4().hex[:6]}")
    # Source device "221g" is the SECOND device for user 221 — the
    # orchestrator already wrote "221" (the bare rename) for the
    # primary, so this one keeps its source name.
    client = _DeviceFakeClient(exists=False)
    dest_id, action = await write_device(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        dest_domain=_DEST,
        device=PreflightUserDevice(
            source_domain="abcrefrigeration.com",
            source_user_ext="221",
            device="221g",
            classify_endpoint_type="physical_phone_active",
            is_destination_writable=True,
            device_provisioning_mac_address="aabbccddeeff",
            device_models_model="Grandstream GRP2615",
            device_provisioning_line=2,
            device_provisioning_sip_transport_protocol="udp",
            device_srtp_enabled="no",
            caller_id_number_emergency="6107606020",
            device_level_call_recording_enabled="no",
            device_push_enabled="no",
            device_force_notify_new_voicemails_enabled="no",
            raw_response={},
        ),
        destination_client=client,
        dest_name="221g",
    )
    assert action == "created"
    assert dest_id == "221g"  # preserved, not renamed to "221"
    # POST creates at the user-devices collection (path uses ext "221"),
    # and the device-name in the body is the explicit dest_name.
    post_path = next(p for m, p in client.calls if m == "POST")
    assert post_path.endswith("/users/221/devices")
    # Mapping records source "221g" -> dest "221g" (no rename collision).
    assert await get_destination_id(db_session, run_id, "device", "221g") == "221g"


async def test_write_device_post_409_retry(db_session, monkeypatch):
    """409 on the rename POST (unexpected residual at the target name)
    is recovered with a DELETE+retry safety net."""
    monkeypatch.setattr("app.services.migration.device._decrypt_sip_password", _fake_decrypt)
    tid, run_id = await _seed_run(db_session, slug=f"s5g-{uuid4().hex[:6]}")
    client = _DeviceFakeClient(exists=False, post_409_first=True)
    dest_id, action = await write_device(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        dest_domain=_DEST,
        device=_device(),
        destination_client=client,
    )
    assert action == "created"
    assert dest_id == "221"
    # GET → DELETE(stale ghost) → POST(409) → DELETE(target) → POST(retry)
    # → GET(poll_until_queryable D7 forced-sync) → PUT(config) → GET(verify).
    assert [m for m, _ in client.calls] == [
        "GET",
        "DELETE",
        "POST",
        "DELETE",
        "POST",
        "GET",
        "PUT",
        "GET",
    ]


async def test_write_device_patches_existing(db_session, monkeypatch):
    """Dest already has the renamed ``221`` — skip POST, just patch
    config; the [*] caller-ID drift converges."""
    monkeypatch.setattr("app.services.migration.device._decrypt_sip_password", _fake_decrypt)
    tid, run_id = await _seed_run(db_session, slug=f"s5p-{uuid4().hex[:6]}")
    client = _DeviceFakeClient(exists=True, current=_drifted_dest_device())
    dest_id, action = await write_device(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        dest_domain=_DEST,
        device=_device(),
        destination_client=client,
    )
    assert action == "patched_exists"
    assert dest_id == "221"
    # GET(exists) → PUT(config) → GET(verify); no POST means no duplicate.
    assert [m for m, _ in client.calls] == ["GET", "PUT", "GET"]
    # Device-level emergency caller-ID converged from the [*] sentinel.
    assert client.state["caller-id-number-emergency"] == "6107606020"


async def test_write_device_warns_when_field_does_not_persist(db_session, monkeypatch, capsys):
    """Drift on a device-config PUT downgrades to a print warning + the
    migration continues (instead of a FATAL RuntimeError). Live-surfaced
    on Atlantech myvoip 2026-05-25: model + caller-id-emergency are
    bound to the platform-phone record at /ns-api/v2/phones/{MAC} and
    silently no-op on the device-detail PUT. Bailing the whole
    migration on per-device drift was wrong — surface as MANUAL ACTION,
    continue with the rest of the chain. The drift line is printed so
    it's visible in run output."""
    monkeypatch.setattr("app.services.migration.device._decrypt_sip_password", _fake_decrypt)
    tid, run_id = await _seed_run(db_session, slug=f"s5u-{uuid4().hex[:6]}")
    # The destination API silently ignores caller-id-number-emergency.
    client = _DeviceFakeClient(
        exists=True,
        current=_drifted_dest_device(),
        ignore_fields={"caller-id-number-emergency"},
    )
    dest_id, action = await write_device(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        dest_domain=_DEST,
        device=_device(),
        destination_client=client,
    )
    assert action == "patched_exists"
    assert dest_id == "221"
    out = capsys.readouterr().out
    assert "caller-id-number-emergency" in out
    assert "MANUAL ACTION" in out
    assert "WARNING" in out


async def test_write_device_idempotent_across_runs(db_session, monkeypatch):
    monkeypatch.setattr("app.services.migration.device._decrypt_sip_password", _fake_decrypt)
    tid1, run1 = await _seed_run(db_session, slug=f"s5i1-{uuid4().hex[:6]}")
    client = _DeviceFakeClient(exists=True, current=_drifted_dest_device())
    _, a1 = await write_device(
        session=db_session,
        migration_run_id=run1,
        tenant_id=tid1,
        dest_domain=_DEST,
        device=_device(),
        destination_client=client,
    )
    state_after_run1 = dict(client.state)

    tid2, run2 = await _seed_run(db_session, slug=f"s5i2-{uuid4().hex[:6]}")
    _, a2 = await write_device(
        session=db_session,
        migration_run_id=run2,
        tenant_id=tid2,
        dest_domain=_DEST,
        device=_device(),
        destination_client=client,
    )
    assert a1 == a2 == "patched_exists"
    assert client.state == state_after_run1
    assert "POST" not in [m for m, _ in client.calls]


async def test_write_device_writes_core_server_from_credential(db_session, monkeypatch):
    """When the destination credential supplies provisioning_core_server,
    write_device PUTs it to /ns-api/v2/phones/{MAC} after the main
    config patch, and the polled re-read confirms it landed."""
    monkeypatch.setattr("app.services.migration.device._decrypt_sip_password", _fake_decrypt)
    monkeypatch.setattr("app.services.migration.device._CORE_SERVER_POLL_INTERVAL", 0.05)
    tid, run_id = await _seed_run(db_session, slug=f"s5cs-{uuid4().hex[:6]}")
    client = _DeviceFakeClient(exists=True, current=_drifted_dest_device())
    _, action = await write_device(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        dest_domain=_DEST,
        device=_device(),
        destination_client=client,
        provisioning_core_server="core1-rkv.uc.atlantech.net",
    )
    assert action == "patched_exists"
    # The platform-level core-server PUT landed at /ns-api/v2/phones/{MAC}.
    core_puts = [
        b for b in client.put_bodies if "device-provisioning-registration-core-server" in b
    ]
    assert core_puts, "expected a core-server PUT"
    assert core_puts[-1]["device-provisioning-registration-core-server"] == (
        "core1-rkv.uc.atlantech.net"
    )
    # The PUT targeted the platform-level path (NOT /users/{ext}/devices/{name}).
    platform_puts = [p for m, p in client.calls if m == "PUT" and "/phones/" in p]
    assert platform_puts, "expected a PUT to /ns-api/v2/phones/{MAC}"
    assert client.state["device-provisioning-registration-core-server"] == (
        "core1-rkv.uc.atlantech.net"
    )


async def test_write_device_skips_core_server_when_already_set(db_session, monkeypatch):
    """Read-first: if the device already shows the target core-server,
    no platform-level PUT is issued (idempotent)."""
    monkeypatch.setattr("app.services.migration.device._decrypt_sip_password", _fake_decrypt)
    tid, run_id = await _seed_run(db_session, slug=f"s5cs2-{uuid4().hex[:6]}")
    current = _drifted_dest_device()
    current["device-provisioning-registration-core-server"] = "core1-rkv.uc.atlantech.net"
    client = _DeviceFakeClient(exists=True, current=current)
    await write_device(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        dest_domain=_DEST,
        device=_device(),
        destination_client=client,
        provisioning_core_server="core1-rkv.uc.atlantech.net",
    )
    # No PUT to the platform /phones path — the read-first short-circuited.
    platform_puts = [p for m, p in client.calls if m == "PUT" and "/phones/" in p]
    assert platform_puts == []


async def test_write_device_warns_when_core_server_does_not_converge(
    db_session, monkeypatch, capsys
):
    """If the polled re-read never shows the target, the writer prints
    a MANUAL ACTION warning and continues — per the 2026-05-25 hotfix
    that converted this FATAL to a print warning so per-device proxy-
    stamp failures don't bail the rest of the device step."""
    monkeypatch.setattr("app.services.migration.device._decrypt_sip_password", _fake_decrypt)
    monkeypatch.setattr("app.services.migration.device._CORE_SERVER_POLL_TIMEOUT", 0.3)
    monkeypatch.setattr("app.services.migration.device._CORE_SERVER_POLL_INTERVAL", 0.05)
    tid, run_id = await _seed_run(db_session, slug=f"s5cs3-{uuid4().hex[:6]}")
    # The fake silently drops the core-server field on PUT — simulating
    # the platform whitelist rejection.
    client = _DeviceFakeClient(
        exists=True,
        current=_drifted_dest_device(),
        ignore_fields={"device-provisioning-registration-core-server"},
    )
    dest_id, _action = await write_device(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        dest_domain=_DEST,
        device=_device(),
        destination_client=client,
        provisioning_core_server="core1-rkv.uc.atlantech.net",
    )
    assert dest_id == "221"
    out = capsys.readouterr().out
    assert "MANUAL ACTION" in out
    assert "core-server" in out
    assert "WARNING" in out


async def test_write_device_warns_when_platform_phones_index_404s(db_session, monkeypatch, capsys):
    """Live-surfaced on koeppellawgroup.com 2026-05-29 (MAC
    805e0c5b74c4): the user-scoped /users/{ext}/devices/{name} write
    succeeded but the platform-level /phones/{MAC} index hadn't
    caught up yet, so the core-server PUT returned 404. A single
    eventually-consistent index entry must not bail the whole device
    step. The writer catches NetSapiensNotFound, emits a clear
    MANUAL ACTION warning, and continues."""
    monkeypatch.setattr("app.services.migration.device._decrypt_sip_password", _fake_decrypt)
    tid, run_id = await _seed_run(db_session, slug=f"s5cs4-{uuid4().hex[:6]}")

    class _Phones404Client(_DeviceFakeClient):
        async def _request_json(self, method, path, *, params=None, json_body=None):
            if method == "PUT" and "/phones/" in path:
                self.calls.append((method, path))
                raise NetSapiensNotFound(f"PUT {path} returned 404", status_code=404)
            return await super()._request_json(method, path, params=params, json_body=json_body)

    client = _Phones404Client(exists=True, current=_drifted_dest_device())
    dest_id, _action = await write_device(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        dest_domain=_DEST,
        device=_device(),
        destination_client=client,
        provisioning_core_server="core1-rkv.uc.atlantech.net",
    )
    assert dest_id == "221"
    out = capsys.readouterr().out
    assert "MANUAL ACTION" in out
    assert "805e" in out or "249ad880eb05" in out  # the MAC the test rig uses
    assert "404" in out


async def test_write_device_applies_operator_overrides(db_session, monkeypatch):
    """device-provisioning-line and device-push-enabled are forced to
    the operator-policy values (line=1, push=no) on every PUT,
    overriding whatever the source captured (here: source line=2)."""
    monkeypatch.setattr("app.services.migration.device._decrypt_sip_password", _fake_decrypt)
    tid, run_id = await _seed_run(db_session, slug=f"s5ov-{uuid4().hex[:6]}")
    client = _DeviceFakeClient(exists=False)
    await write_device(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        dest_domain=_DEST,
        device=_device(),  # source ships device_provisioning_line=2
        destination_client=client,
    )
    # The config PUT carries the overrides, regardless of source.
    assert client.put_bodies, "expected at least one PUT"
    put_body = client.put_bodies[0]
    assert put_body["device-provisioning-line"] == 1
    assert put_body["device-push-enabled"] == "no"


async def test_write_user_mode_device_creates_with_slim_payload(db_session):
    """Live-surfaced 2026-05-28 24-7fireprotection: softphone clients
    (Acrobits/NetSapiens mobile/etc.) need a destination device record
    for SIP REGISTER to land, but they auth via the user's credentials
    — no per-device SIP password, no MAC. The user-mode writer creates
    a minimal record (device name + line + push-enabled + provisioning
    username), preserving the source device name (200i/200a/200d etc.)
    since operators encode the app type in the suffix."""
    from app.services.migration.device import write_user_mode_device

    tid, run_id = await _seed_run(db_session, slug=f"s5um-{uuid4().hex[:6]}")
    softphone = PreflightUserDevice(
        source_domain="24-7fireprotection.com",
        source_user_ext="202",
        device="202m",  # operator-chosen mobile suffix
        classify_endpoint_type="acrobits_softphone",
        is_destination_writable=True,
        login_username="202@24-7fireprotection.com",
        raw_response={},
    )

    posted_body: dict[str, object] | None = None

    class _CaptureClient:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str]] = []

        async def _request_json(self, method, path, *, params=None, json_body=None):
            nonlocal posted_body
            self.calls.append((method, path))
            if method == "GET":
                # No existing device → trigger the POST branch.
                raise NetSapiensNotFound(f"GET {path} returned 404", status_code=404)
            if method == "POST":
                posted_body = json_body
                return {}
            return {}

    client = _CaptureClient()
    dest_name, action = await write_user_mode_device(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        dest_domain="24-7fireprotection.com",
        device=softphone,
        destination_client=client,
    )

    assert action == "created"
    assert dest_name == "202m"  # source name preserved, NO bare-ext rename
    # GET (404) → POST.
    assert [m for m, _ in client.calls] == ["GET", "POST"]
    assert posted_body is not None
    assert posted_body["device"] == "202m"
    # No SIP password, no MAC, no model
    assert "device-sip-registration-password" not in posted_body
    assert "device-provisioning-mac-address" not in posted_body
    assert "device-models-model" not in posted_body
    # Operator-policy overrides applied (same as physical-phone writer)
    assert posted_body["device-provisioning-line"] == 1
    assert posted_body["device-push-enabled"] == "no"
    # Provisioning username hint set from login_username
    assert posted_body["device-provisioning-username"] == "202@24-7fireprotection.com"


def test_device_skip_warning_flags_only_ghost_and_unknown():
    """Post-2026-05-28 (user-mode device writer shipped): softphone
    variants (acrobits_softphone, netsapiens_mobile_ios/android) are
    NOW migrated via write_user_mode_device — they no longer appear
    in this warning. Only genuine skips remain: ghost records (auto-
    provisioned by NetSapiens at user-create) and unknown-UA endpoints
    where the classifier's allowlist + fallback didn't fire."""

    def _dev(ext: str, kind: str) -> PreflightUserDevice:
        return PreflightUserDevice(
            source_domain="abcrefrigeration.com",
            source_user_ext=ext,
            device=f"{ext}c",
            classify_endpoint_type=kind,
            is_destination_writable=False,  # is_destination_writable now irrelevant; filter is by variant
            raw_response={},
        )

    # No ghosts / unknowns → no warning, even if other variants present.
    assert (
        device_skip_warning(
            [
                _dev("221", "physical_phone_active"),
                _dev("222", "acrobits_softphone"),
                _dev("223", "netsapiens_mobile_ios"),
            ]
        )
        is None
    )
    # Ghost + unknown surface in the warning; softphones excluded.
    warning = device_skip_warning(
        [
            _dev("221", "physical_phone_active"),
            _dev("222", "acrobits_softphone"),  # now migrated — not flagged
            _dev("224", "physical_phone_ghost"),  # auto-provisioned, skipped
            _dev("225", "unknown_endpoint"),  # UA didn't match, skipped
        ]
    )
    assert warning is not None
    assert "2 endpoint(s) NOT migrated" in warning
    assert "physical_phone_ghost" in warning
    assert "unknown_endpoint" in warning
    assert "acrobits_softphone" not in warning
    assert "MANUAL ACTION" in warning


async def test_write_answer_rule_creates(db_session):
    tid, run_id = await _seed_run(db_session, slug=f"s5a-{uuid4().hex[:6]}")
    rule = PreflightUserAnswerRule(
        source_domain="abcrefrigeration.com",
        source_user_ext="225",
        source_time_frame_name="Night",
        ordinal_priority=0,
        is_active=False,
        enabled="yes",
        raw_response={"forward-always": {"enabled": "yes", "parameters": ["aa_"]}},
    )
    client = _FakeClient()
    dest_id, action = await write_answer_rule(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        dest_domain=_DEST,
        answer_rule=rule,
        destination_client=client,
    )
    assert action == "created"
    assert dest_id == "225:0"
    assert [m for m, _ in client.calls] == ["GET", "POST"]
    assert await get_destination_id(db_session, run_id, "answer_rule", "225:0") == "Night"


class _ExistingRuleClient:
    """Fake whose GET returns pre-configured answer rules; PUT/POST → {}."""

    def __init__(self, rules: list[dict]) -> None:
        self._rules = rules
        self.calls: list[tuple[str, str]] = []

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        json_body: dict | None = None,
    ):
        self.calls.append((method, path))
        return self._rules if method == "GET" else {}


async def test_write_answer_rule_409_post_falls_back_to_patch(db_session):
    """Live-surfaced on fontainmechanical.com.mv 2026-05-26: the read-
    first GET on /users/{ext}/answerrules doesn't always surface every
    existing rule (same per-tab listing quirk as /addresses). When the
    list returns no match but the POST 409s, the writer patches the
    existing rule with the source field values and records as
    patched_exists — same shape as the address 409 fallback (ba7aec6)."""
    from app.engine.netsapiens.errors import NetSapiensError

    tid, run_id = await _seed_run(db_session, slug=f"s5a409-{uuid4().hex[:6]}")
    rule = PreflightUserAnswerRule(
        source_domain="fontainmechanical.com.mv",
        source_user_ext="333",
        source_time_frame_name="Night",
        ordinal_priority=0,
        is_active=False,
        enabled="yes",
        raw_response={"forward-always": {"enabled": "yes", "parameters": ["aa_"]}},
    )

    class _Conflict409Client:
        def __init__(self):
            self.calls: list[tuple[str, str]] = []

        async def _request_json(self, method, path, *, params=None, json_body=None):
            self.calls.append((method, path))
            if method == "GET":
                return []  # listing doesn't surface the existing row (the bug)
            if method == "POST":
                raise NetSapiensError(f"POST {path} returned 409", status_code=409)
            return {}

    client = _Conflict409Client()
    dest_id, action = await write_answer_rule(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        dest_domain=_DEST,
        answer_rule=rule,
        destination_client=client,
    )
    assert action == "patched_exists"
    assert dest_id == "333:0"
    # GET list (no match) → POST (409) → PUT (the fallback).
    assert [m for m, _ in client.calls] == ["GET", "POST", "PUT"]


async def test_write_answer_rule_skips_on_auth_error_with_warning(db_session):
    """Live-surfaced 2026-05-28 on myvoip.myvoip user 200: the read-
    first GET on /users/{ext}/answerrules can return 401 (after token
    refresh) on freshly-created destination users that haven't logged
    in yet — NetSapiens lazily materializes the sub-resource. A
    single auth-degraded sub-resource must NOT abort the whole run;
    the writer skips the rule with a clear MANUAL ACTION warning."""
    from app.engine.netsapiens.errors import NetSapiensAuthError
    from app.services.migration._warnings import install_warning_collector

    tid, run_id = await _seed_run(db_session, slug=f"s5a401-{uuid4().hex[:6]}")
    rule = PreflightUserAnswerRule(
        source_domain="myvoip.mv",
        source_user_ext="200",
        source_time_frame_name="Night",
        ordinal_priority=0,
        is_active=False,
        enabled="yes",
        raw_response={"forward-always": {"enabled": "yes", "parameters": ["aa_"]}},
    )

    class _Auth401Client:
        def __init__(self):
            self.calls: list[tuple[str, str]] = []

        async def _request_json(self, method, path, *, params=None, json_body=None):
            self.calls.append((method, path))
            if method == "GET":
                raise NetSapiensAuthError(
                    f"GET {path} returned 401 after token refresh", status_code=401
                )
            return {}

    warnings: list[str] = []
    install_warning_collector(warnings)
    client = _Auth401Client()
    dest_id, action = await write_answer_rule(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        dest_domain=_DEST,
        answer_rule=rule,
        destination_client=client,
    )
    assert action == "skipped_auth_failed"
    assert dest_id == "200:0"
    # No POST / PUT after the 401 — the writer returns early.
    assert [m for m, _ in client.calls] == ["GET"]
    assert any("200:0" in w and "401" in w and "MANUAL ACTION" in w for w in warnings)


async def test_write_answer_rule_patches_default_star_rule_on_skipped_exists(db_session):
    tid, run_id = await _seed_run(db_session, slug=f"s5ar-{uuid4().hex[:6]}")
    rule = PreflightUserAnswerRule(
        source_domain="abcrefrigeration.com",
        source_user_ext="221",
        source_time_frame_name="*",
        ordinal_priority=99,
        is_active=True,
        enabled="no",  # source disabled the default rule; dest default is "yes"
        raw_response={"do-not-disturb": {"enabled": "no", "parameters": []}},
    )
    client = _ExistingRuleClient([{"time-frame": "*", "user": "221", "enabled": "yes"}])
    dest_id, action = await write_answer_rule(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        dest_domain=_DEST,
        answer_rule=rule,
        destination_client=client,
    )
    assert action == "patched_exists"
    assert dest_id == "221:99"
    # GET list → match the "*" rule → PUT it with source fields.
    assert [m for m, _ in client.calls] == ["GET", "PUT"]
    got = await get_destination_id(db_session, run_id, "answer_rule", "221:99")
    assert got == "*"
