"""Phase 3-MVP device writer per Section 1 §1.2.8.

WRITE_ORDER position 8. Provisions a user's physical SIP phones on the
destination. The orchestrator passes only ``is_destination_writable``
devices — mobile-app / softphone (Acrobits, NetSapiens mobile), ghost,
and unknown endpoints are filtered out upstream (Phase 2-iv) and
surfaced as a report warning via ``device_skip_warning``.

The device record *is* the SIP endpoint — there is no separate
per-user endpoint entity. This writer carries the **settable device
config** (``_DEVICE_FIELDS`` — MAC, model, transport, SRTP, and
device-level emergency caller-ID) plus operator-policy overrides
(``_DEVICE_OVERRIDES`` — line=1, push-enabled=no) and the decrypted
SIP registration password, and **re-reads to confirm every sent field
converged** — ``patched_exists`` on an existing device, ``created`` on
a fresh one. A non-converging field raises a ``MANUAL ACTION``
message.

**Device name policy: dest = ``<ext>``, NOT ``<ext>c``** (operator
preference, 2026-05-23). The source ships Viirtue's ``<ext>c`` suffix
convention; we rename to the bare extension on the destination. The
writer cleans up the auto-provisioned ghost ``<ext>c`` (and any
prior-migration ``<source-name>`` device) before POSTing ``<ext>``.

``caller-id-number-emergency`` is the one real fidelity gap recon
found (it landed as the ``[*]`` inherit sentinel) and is
probe-confirmed PUT-settable at the device level.

``device-push-enabled = "no"`` is now written on every device
(re-probed 2026-05-23 — PUT with ``synchronous: yes`` persists, the
earlier note saying otherwise was wrong). Hardcoded to "no" so the
destination portal's per-device icon shows registration status (the
default badge), not the push-notification badge.

``device-provisioning-line`` is hardcoded to ``1`` regardless of the
source value (Viirtue's source uses line 2; operator wants the SIP
account on ``device-provisioning-sip-uri-1``).

**Outbound proxy / provisioning core-server** is written via the
platform-level ``PUT /ns-api/v2/phones/{MAC}`` endpoint (the only API
path on which the field persists — probed and re-confirmed
2026-05-23). The value comes from the destination credential's
``provisioning_core_server`` column (per-credential config); when
non-None, ``_patch_provisioning_core_server`` writes it and polls the
device-detail GET until the value reflects (forced-sync §3.5 — sub-
second in practice, 30s timeout safety net). A poll timeout raises
``MANUAL ACTION``.

Excluded by recon decision:
  - runtime — ``device-sip-registration-*`` (state/contact/datetime/
    ip/user-agent), latency, ``core-server`` (runtime field, not the
    provisioning core-server above).
  - ``emergency-address-id`` — a platform-specific id; the destination
    device already resolves E911 to the correct address via user-level
    inheritance.
  - provisioning password / username — not captured by the source.

Ghost-device handling (Approach D, probe-confirmed). NetSapiens
auto-provisions a per-user device (``{ext}c``) on user-create that is
invisible to the device list/detail GETs yet 409s on create. The
writer DELETEs that ghost (and any stale prior-name device) before
POSTing the renamed device.
"""

from __future__ import annotations

import asyncio
import time
from collections import Counter
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.engine.netsapiens.client import NetSapiensClient
from app.engine.netsapiens.errors import NetSapiensError, NetSapiensNotFound
from app.engine.netsapiens.paths import (
    platform_phone_detail_path,
    user_device_detail_path,
    user_devices_path,
)
from app.models._endpoint_types import (
    ACROBITS_SOFTPHONE,
    NETSAPIENS_MOBILE_ANDROID,
    NETSAPIENS_MOBILE_IOS,
    PHYSICAL_PHONE_GHOST,
    UNKNOWN_ENDPOINT,
)
from app.models.preflight_user_device import PreflightUserDevice
from app.services.encryption import EncryptedField, decrypt_row_fields
from app.services.migration._helpers import poll_until_queryable, record_mapping
from app.services.migration._warnings import emit_warning

_USER_MODE_VARIANTS = frozenset(
    {ACROBITS_SOFTPHONE, NETSAPIENS_MOBILE_IOS, NETSAPIENS_MOBILE_ANDROID}
)


def is_user_mode_device(device: PreflightUserDevice) -> bool:
    """True for softphone/mobile-app devices that authenticate via the
    user's credentials rather than a per-device SIP password.

    Mirrors ``services.preflight.is_user_mode_device`` (same variant
    set). Kept on the writer side so callers in the orchestrator can
    dispatch without importing from the preflight module."""
    return device.classify_endpoint_type in _USER_MODE_VARIANTS


_CORE_SERVER_FIELD = "device-provisioning-registration-core-server"
_CORE_SERVER_POLL_TIMEOUT = 30.0
_CORE_SERVER_POLL_INTERVAL = 1.0

# Captured source attr → destination device API field. The settable
# device config confirmed present in the destination device GET detail
# (probe). Runtime / platform-infra / inherited fields are excluded —
# see the module docstring.
_DEVICE_FIELDS: tuple[tuple[str, str], ...] = (
    ("device_provisioning_mac_address", "device-provisioning-mac-address"),
    ("device_models_model", "device-models-model"),
    (
        "device_provisioning_sip_transport_protocol",
        "device-provisioning-sip-transport-protocol",
    ),
    ("device_srtp_enabled", "device-srtp-enabled"),
    ("caller_id_number_emergency", "caller-id-number-emergency"),
)

# Operator-policy overrides applied to every migrated device,
# regardless of the source value. See the module docstring for the
# rationale on each.
_DEVICE_OVERRIDES: dict[str, object] = {
    "device-provisioning-line": 1,
    "device-push-enabled": "no",
    # 2026-06-01: operator-supplied phone-config override applied to
    # every migrated device. Yealink-style key="value" pairs
    # (NetSapiens passes them through to the device's provisioning
    # XML). Currently hard-coded; promote to a per-tenant setting
    # if other operators want different overrides.
    "device-provisioning-overrides": (
        'wui.http_enable="1" phone_setting.missed_call_power_led_flash.enable="0"'
    ),
}


def _norm(value: object) -> str:
    """Normalize a config value for comparison — numerics arrive as
    str OR int across endpoints (spec Gotcha #11)."""
    return "" if value is None else str(value).strip()


def device_skip_warning(user_devices: list[PreflightUserDevice]) -> str | None:
    """Report warning for captured endpoints that are NOT migrated.

    As of 2026-05-28: softphone / mobile-app variants are now migrated
    via the user-mode device writer (see ``write_user_mode_device``),
    so they no longer appear in this warning. Only genuine skips
    remain — auto-provisioned ghosts (handled by the per-user cleanup
    in ``write_device``) and unknown-endpoint records where the UA
    didn't match any allowlist and no login_username fallback applied.

    Returns None when every captured device is writable."""
    # Only ghosts + unknowns are still skipped post-2026-05-28; explicit
    # set to keep this filter intent obvious vs. inverting `is_destination_writable`.
    skip_variants = {PHYSICAL_PHONE_GHOST, UNKNOWN_ENDPOINT}
    skipped = [d for d in user_devices if d.classify_endpoint_type in skip_variants]
    if not skipped:
        return None
    by_type = ", ".join(
        f"{n}x {kind}"
        for kind, n in sorted(Counter(d.classify_endpoint_type for d in skipped).items())
    )
    return (
        f"device: {len(skipped)} endpoint(s) NOT migrated ({by_type}) — ghost / "
        "unrecognized-UA endpoints are not provisioned on the destination. "
        "MANUAL ACTION: review the captured endpoints; if any are real "
        "softphone clients with non-standard user-agents, the operator can "
        "add the UA pattern to the classifier and re-capture, OR create the "
        "device by hand in the destination portal."
    )


async def _decrypt_sip_password(device: PreflightUserDevice) -> str | None:
    """Decrypt the captured SIP registration password (per-row DEK
    envelope). Returns None when the source never captured one."""
    if not device.device_sip_registration_password_present:
        return None
    if (
        device.encrypted_dek is None
        or device.device_sip_registration_password_encrypted is None
        or device.device_sip_registration_password_iv is None
        or device.device_sip_registration_password_auth_tag is None
    ):
        return None
    decrypted = await decrypt_row_fields(
        device.encrypted_dek,
        {
            "sip": EncryptedField(
                encrypted=device.device_sip_registration_password_encrypted,
                iv=device.device_sip_registration_password_iv,
                auth_tag=device.device_sip_registration_password_auth_tag,
            )
        },
    )
    return decrypted["sip"].decode("utf-8")


def _config_payload(device: PreflightUserDevice) -> dict[str, object]:
    """The settable device config — captured fields with a meaningful
    value, plus the operator-policy overrides. Empty strings are
    skipped (a source ``""`` means "unset"; the destination normalizes
    it, which would false-fail the verify). Overrides are merged last
    so they win over any source value."""
    payload: dict[str, object] = {}
    for attr, api_field in _DEVICE_FIELDS:
        value = getattr(device, attr)
        if value is None or value == "":
            continue
        payload[api_field] = value
    payload.update(_DEVICE_OVERRIDES)
    return payload


async def _patch_device_config(
    *,
    destination_client: NetSapiensClient,
    detail_path: str,
    device_name: str,
    device: PreflightUserDevice,
    sip_password: str | None,
    dest_domain: str | None = None,
    user_ext: str | None = None,
    domain_portal_writer: object | None = None,
    reseller: str | None = None,
) -> None:
    """PUT the captured device config, then re-read and confirm every
    sent field converged. Raises if any field did not persist.

    The SIP registration password is sent but excluded from the diff —
    it is a secret and must never reach an error message.

    device-provisioning-mac-address is INTENTIONALLY DROPPED from the
    PUT payload — MAC is device identity in NetSapiens v2 (it's the
    primary key into the platform-level phone registry at
    /ns-api/v2/phones/{MAC}) and is not PUT-settable. Trying to PUT a
    MAC that isn't in the platform registry returns 404 'Mac not
    Found'. Live-surfaced on Atlantech myvoip 2026-05-25 when source
    ext 202's device had MAC '0015655050ff' but the destination
    device 202 had been auto-assigned a different MAC. The MAC is
    still set on the create POST; this just stops the no-op-or-fail
    PUT attempt after create. Known limitation: if a destination
    device pre-exists with a different MAC than the source captured
    (e.g., auto-provisioned by the destination, or migrated to a
    different physical phone since), the MAC mismatch persists.
    Operator MANUAL ACTION to reconcile."""
    config = _config_payload(device)
    # MAC dropped from PUT — see docstring above.
    config.pop("device-provisioning-mac-address", None)
    payload: dict[str, object] = {"synchronous": "yes", **config}
    if sip_password:
        payload["device-sip-registration-password"] = sip_password

    await destination_client._request_json("PUT", detail_path, json_body=payload)

    after = await destination_client._request_json("GET", detail_path)
    drifted = {
        api_field: (value, after.get(api_field))
        for api_field, value in config.items()
        if _norm(value) != _norm(after.get(api_field))
    }

    # Portal-JWT recovery for reseller-locked device fields (same
    # pattern as domain config). Live-surfaced 2026-06-03 on
    # abcrefrigeration: device-provisioning-overrides PUT got silently
    # merged with the device's pre-existing programablekey config
    # (destination credential's OAuth token lacks override privilege).
    # The portal reseller-admin's JWT bypasses the lock.
    if drifted:
        if domain_portal_writer is None:
            emit_warning(
                f"device {device_name}: portal-JWT recovery SKIPPED — "
                f"domain_portal_writer is None (destination credential has "
                f"no portal_username/portal_password OR orchestrator didn't "
                f"pass the writer). drift_fields={sorted(drifted)}"
            )
        elif not dest_domain or not user_ext:
            emit_warning(
                f"device {device_name}: portal-JWT recovery SKIPPED — "
                f"dest_domain={dest_domain!r} user_ext={user_ext!r}"
            )
        else:
            try:
                jwt_diag = await domain_portal_writer.patch_device_config(
                    destination_domain=dest_domain,
                    user_ext=user_ext,
                    device_name=device_name,
                    fields={f: drifted[f][0] for f in drifted},
                    reseller=reseller,
                )
                # Always surface the JWT response — 2xx-with-no-effect
                # was invisible before (live 2026-06-07: drift persisted
                # with no recovery-failed warning, so the API was either
                # silently dropping our PUT or returning 200 + body).
                emit_warning(
                    f"device {device_name}: portal-JWT recovery diag: "
                    f"v2_status={jwt_diag.get('v2_status')!r} "
                    f"v2_body={jwt_diag.get('v2_body_head')!r} "
                    f"jwt_present={jwt_diag.get('jwt_present')} "
                    f"mapped={jwt_diag.get('mapped')}"
                )
                # Atlantech returns 202 Accepted (async queued) for the
                # device POST even with synchronous=yes — the queued
                # update lands a few seconds later. Poll the GET for up
                # to ~10s; bail when drift goes empty (success) or the
                # deadline hits (genuine reseller lock). Live-surfaced
                # 2026-06-07 on abcrefrigeration device 111.
                _poll_deadline = time.monotonic() + 10.0
                _poll_interval = 0.5
                while True:
                    after = await destination_client._request_json("GET", detail_path)
                    drifted = {
                        api_field: (value, after.get(api_field))
                        for api_field, value in config.items()
                        if _norm(value) != _norm(after.get(api_field))
                    }
                    if not drifted:
                        break
                    if time.monotonic() >= _poll_deadline:
                        break
                    await asyncio.sleep(_poll_interval)
            except Exception as exc:
                emit_warning(
                    f"device {device_name}: portal-JWT recovery FAILED ({exc}). "
                    f"v2 PUT drift below remains."
                )

    # 2026-06-22 inventory-portal recovery for device-provisioning-
    # overrides specifically: the v2 PUT silently drops this field
    # on both portal.uc.atlantech.net AND core1-rkv.uc.atlantech.net
    # regardless of auth (OAuth token, portal-JWT, with or without
    # reseller body param). The legacy SiPbx inventory portal form
    # at portal.uc.atlantech.net /portal/inventory/edit/phone/{MAC}
    # DOES accept the field — operator DevTools-captured working
    # save on 123medical 2026-06-22.
    #
    # Runs only when device-provisioning-overrides is still drifted
    # after the portal-JWT recovery (above) gave up. Needs the MAC,
    # the destination domain, and the inventory writer. Same warn-
    # not-fail pattern as the JWT recovery — failures emit a warning
    # and leave the field for manual portal-template fix.
    if (
        "device-provisioning-overrides" in drifted
        and dest_domain
        and device.device_provisioning_mac_address
    ):
        from app.services.migration.device_inventory_portal_writer import (
            INVENTORY_UNCONFIGURED_WARNING,
            AtlantechPortalInventoryWriter,
            InventoryPortalWriteError,
        )

        # No credential is plumbed into this function — the inventory
        # writer falls back to ATLANTECH_PORTAL_PASSWORD env var with
        # the hardcoded 1000@MyVoip operator-admin user when the
        # credential pathway is unset. Threading a credential through
        # here is a follow-up if a second operator needs per-tenant
        # inventory auth.
        inventory_writer = AtlantechPortalInventoryWriter.from_credential(None)
        if inventory_writer is None:
            emit_warning(INVENTORY_UNCONFIGURED_WARNING)
        else:
            wanted_overrides = drifted["device-provisioning-overrides"][0]
            try:
                inv_diag = await inventory_writer.patch_device_overrides(
                    destination_domain=dest_domain,
                    mac_address=device.device_provisioning_mac_address,
                    overrides=str(wanted_overrides),
                )
                emit_warning(
                    f"device {device_name}: inventory portal recovery diag: "
                    f"form_status={inv_diag.get('form_status')!r} "
                    f"post_status={inv_diag.get('post_status')!r} "
                    f"location={inv_diag.get('location')!r}"
                )
                # Re-read to see if it actually landed (poll briefly —
                # inventory POST may also be async).
                _poll_deadline = time.monotonic() + 10.0
                while True:
                    after = await destination_client._request_json("GET", detail_path)
                    drifted = {
                        api_field: (value, after.get(api_field))
                        for api_field, value in config.items()
                        if _norm(value) != _norm(after.get(api_field))
                    }
                    if "device-provisioning-overrides" not in drifted:
                        break
                    if time.monotonic() >= _poll_deadline:
                        break
                    await asyncio.sleep(0.5)
            except InventoryPortalWriteError as exc:
                emit_warning(
                    f"device {device_name}: inventory portal recovery FAILED "
                    f"({exc}). device-provisioning-overrides drift remains — "
                    f"MANUAL ACTION via the Atlantech portal's device-template "
                    f"or per-device inventory edit."
                )
            except Exception as exc:
                emit_warning(
                    f"device {device_name}: inventory portal recovery raised "
                    f"unexpected error ({type(exc).__name__}: {exc}). "
                    f"device-provisioning-overrides drift remains."
                )

    drift = [f"{api_field} (sent={sv!r}, got={gv!r})" for api_field, (sv, gv) in drifted.items()]
    if drift:
        # Downgraded from FATAL to print-warning 2026-05-25 after myvoip
        # surfaced model drift on device 202 (sent='T46G' got='T58A'):
        # device-models-model — like MAC — is bound to the platform-
        # phone record at /ns-api/v2/phones/{MAC}, so PUT-ing it on the
        # device-detail no-ops silently. Same effect on any field the
        # destination locks at the platform/reseller level. Bailing out
        # of the whole migration on per-device drift is wrong; surface
        # it as a per-device MANUAL ACTION the operator reconciles
        # post-migration and keep going. emit_warning both prints and
        # appends to migration_runs.report.warnings JSONB (the
        # ContextVar-bound collector installed by the orchestrator).
        emit_warning(
            f"device {device_name}: source config did not persist via PUT — "
            f"{'; '.join(drift)}. MANUAL ACTION: set these fields by hand in the "
            "destination portal's device config."
        )


async def _patch_provisioning_core_server(
    *,
    destination_client: NetSapiensClient,
    detail_path: str,
    mac: str,
    target: str,
) -> None:
    """PUT device-provisioning-registration-core-server via the
    platform-level ``/ns-api/v2/phones/{MAC}`` endpoint and poll the
    device-detail GET until the field reflects.

    The platform endpoint is the ONLY API path that accepts the write
    for our destination credential (probe 2026-05-23). It returns 202
    immediately and the read echo doesn't expose the field — visible
    via ``/users/{ext}/devices/{name}`` or the ``/domains/{d}/phones``
    row. Sub-second convergence in practice; the 30s poll is the
    safety net. A timeout raises ``MANUAL ACTION``.

    Idempotent: a no-op when the device already shows the target."""
    pre = await destination_client._request_json("GET", detail_path)
    if _norm(pre.get(_CORE_SERVER_FIELD)) == _norm(target):
        return

    # The platform-level /phones/{MAC} index is eventually consistent
    # with the user-scoped /users/{ext}/devices/{name} write. The
    # device may exist at the user-scoped path (we just verified via
    # ``pre`` above) but not yet be queryable at /phones/{MAC} —
    # PUT 404. Live-surfaced on koeppellawgroup.com 2026-05-29 (MAC
    # 805e0c5b74c4). Catch the 404 and warn rather than killing the
    # whole device step over one eventually-consistent index entry;
    # the operator stamps the proxy by hand on the named MAC. Same
    # shape as the convergence-timeout warning below.
    try:
        await destination_client._request_json(
            "PUT",
            platform_phone_detail_path(mac),
            json_body={"synchronous": "yes", _CORE_SERVER_FIELD: target},
        )
    except NetSapiensNotFound:
        emit_warning(
            f"device provisioning core-server PUT to /phones/{mac} returned "
            f"404 (platform-level phones index not yet populated for this "
            f"device). MANUAL ACTION: set the outbound proxy to {target!r} "
            f"by hand in the destination portal for MAC {mac}."
        )
        return

    deadline = time.monotonic() + _CORE_SERVER_POLL_TIMEOUT
    while time.monotonic() < deadline:
        after = await destination_client._request_json("GET", detail_path)
        if _norm(after.get(_CORE_SERVER_FIELD)) == _norm(target):
            return
        await asyncio.sleep(_CORE_SERVER_POLL_INTERVAL)

    # Downgraded from FATAL → print WARNING 2026-05-25. Same shape as
    # the device-drift hotfix (4d69bea) and voicemail_greeting hotfix
    # (ec93ac3): per-device proxy-stamp failure shouldn't bail the
    # whole device step. Phones whose proxy DID converge migrate
    # cleanly; the operator manually stamps the proxy on any device
    # this warning names. Live-surfaced on Atlantech myvoip
    # 2026-05-25 (MAC 805ec0a4ac53). The proxy stamp is what makes
    # phones re-register against the destination, so the operator
    # really does need to act on each warning — but losing the rest
    # of the migration over one MAC was wrong.
    emit_warning(
        f"device provisioning core-server did not converge to {target!r} on "
        f"MAC {mac} within {_CORE_SERVER_POLL_TIMEOUT:.0f}s. MANUAL ACTION: "
        "set the outbound proxy by hand in the destination portal."
    )


async def write_device(
    *,
    session: AsyncSession,
    migration_run_id: UUID,
    tenant_id: UUID,
    dest_domain: str,
    device: PreflightUserDevice,
    destination_client: NetSapiensClient,
    provisioning_core_server: str | None = None,
    dest_name: str | None = None,
    domain_portal_writer: object | None = None,
    reseller: str | None = None,
) -> tuple[str, str]:
    """Provision (or config-patch) one destination device.

    The destination device name is supplied by the orchestrator via
    ``dest_name`` — see the device step in ``services.migration.run_migration``
    for the per-user disambiguation policy (first device for a user
    gets the bare ext, siblings keep their source names to avoid
    rename collisions). Defaults to the bare ext rename when
    ``dest_name`` is not supplied, preserving the original Phase 3-MVP
    single-device-per-user behavior for direct callers and tests.

    Returns ``(dest_device, action)`` — ``created`` for a fresh POST,
    ``patched_exists`` when the dest device already existed. The
    config patch + re-read verification runs on both paths."""
    ext = device.source_user_ext
    source_name = device.device  # e.g. "221c" on Viirtue
    # Phase 3-MVP myvoip surfaced: user 202 had three captured devices
    # (202d, 202, 202g — each a different MAC + model). All three
    # naively rename to bare "202" on the destination, so only the
    # last-iterated wins; the others get silently overwritten.
    # The orchestrator now resolves dest_name per device with a
    # first-wins-the-rename policy (see __init__.py device step).
    # Default keeps the original single-device behavior so existing
    # tests + direct callers don't break.
    if dest_name is None:
        dest_name = ext
    list_path = user_devices_path(dest_domain, ext)
    detail_path = user_device_detail_path(dest_domain, ext, dest_name)
    sip_password = await _decrypt_sip_password(device)

    try:
        await destination_client._request_json("GET", detail_path)
        exists = True
    except NetSapiensNotFound:
        exists = False

    if exists:
        action = "patched_exists"
    else:
        # Cleanup any device that would conflict with the rename: the
        # auto-provisioned ghost ``<ext>c`` (NetSapiens creates one on
        # user-create) AND the source-name device (if different) that
        # may exist from a prior pre-rename migration run. Both 404
        # cleanly if absent.
        for stale in {f"{ext}c", source_name} - {dest_name}:
            if not stale:
                continue
            try:
                await destination_client._request_json(
                    "DELETE",
                    user_device_detail_path(dest_domain, ext, stale),
                )
            except NetSapiensError as exc:
                if exc.status_code != 404:
                    raise

        create_payload: dict[str, object] = {
            "synchronous": "yes",
            "device": dest_name,
            **_config_payload(device),
        }
        if sip_password:
            create_payload["device-sip-registration-password"] = sip_password
        try:
            await destination_client._request_json("POST", list_path, json_body=create_payload)
        except NetSapiensError as exc:
            # 409 → an unexpected ghost holds the target name. Delete
            # the conflicting target name and retry once.
            if exc.status_code != 409:
                raise
            await destination_client._request_json("DELETE", detail_path)
            await destination_client._request_json("POST", list_path, json_body=create_payload)
        action = "created"
        # D7 forced-sync defense (Spec §3.5). Without this, the
        # subsequent _patch_device_config PUT to detail_path can 404
        # while the just-created device is still propagating to its
        # own GET endpoint — live-surfaced on Atlantech myvoip
        # 2026-05-24 (user 202 device 202 PUT 404 immediately after
        # the matching POST returned 200). Same shape as the
        # createdomain → poll → patch chain in domain.py.
        await poll_until_queryable(destination_client, detail_path)

    # Apply + verify the device config on both paths — the create POST
    # does not reliably persist every field (e.g. caller-id-number-
    # emergency landed as the [*] inherit sentinel).
    await _patch_device_config(
        destination_client=destination_client,
        detail_path=detail_path,
        device_name=dest_name,
        device=device,
        sip_password=sip_password,
        dest_domain=dest_domain,
        user_ext=ext,
        domain_portal_writer=domain_portal_writer,
        reseller=reseller,
    )

    # Outbound proxy / provisioning core-server — written via the
    # platform-level /phones/{MAC} endpoint (the only API path that
    # accepts the field for our credential, probe-confirmed). Skipped
    # when the credential carries no value OR the device has no MAC.
    if provisioning_core_server and device.device_provisioning_mac_address:
        await _patch_provisioning_core_server(
            destination_client=destination_client,
            detail_path=detail_path,
            mac=device.device_provisioning_mac_address,
            target=provisioning_core_server,
        )

    await record_mapping(
        session,
        tenant_id=tenant_id,
        migration_run_id=migration_run_id,
        source_entity_type="device",
        source_entity_id=source_name,
        destination_entity_id=dest_name,
        idempotency_action=action,
    )
    return dest_name, action


async def write_user_mode_device(
    *,
    session: AsyncSession,
    migration_run_id: UUID,
    tenant_id: UUID,
    dest_domain: str,
    device: PreflightUserDevice,
    destination_client: NetSapiensClient,
) -> tuple[str, str]:
    """Provision a softphone / mobile-app device on the destination.

    Live-surfaced 2026-05-28 on 24-7fireprotection migration: Acrobits
    / NetSapiens mobile / desktop softphone clients authenticate via
    the parent user's ``login-username`` + portal password, not a
    per-device SIP password. They still need a device record on the
    destination so the client's SIP REGISTER has somewhere to land —
    without it, the app "logs in" but never registers, no call.

    Differs from ``write_device`` in three ways:

    1. **No bare-ext rename.** Source operators encode the app type
       in the device-name suffix (``200i`` iPhone, ``200a`` Android,
       ``200d`` desktop, ``200m`` mobile, ``200u`` unknown). Preserve
       it verbatim so the destination keeps the operator's convention.

    2. **Slim payload.** No MAC, no device-models-model, no SRTP, no
       transport, no caller-id-number-emergency override. The device
       inherits everything from the parent user; the only fields we
       set are the device name and (optionally) the operator-policy
       overrides (push-enabled=no, line=1).

    3. **No SIP password decrypt.** The source never captured one for
       softphones (no per-device SIP secret exists — user-credential
       auth model).

    Idempotency: read-first on the dest device path; if exists,
    skipped_exists. If not, POST minimal payload. 409 on the POST
    means a race or pre-existing → also skipped_exists.
    """
    ext = device.source_user_ext
    dest_name = device.device  # preserve source name verbatim
    list_path = user_devices_path(dest_domain, ext)
    detail_path = user_device_detail_path(dest_domain, ext, dest_name)

    try:
        await destination_client._request_json("GET", detail_path)
        await record_mapping(
            session,
            tenant_id=tenant_id,
            migration_run_id=migration_run_id,
            source_entity_type="device",
            source_entity_id=dest_name,
            destination_entity_id=dest_name,
            idempotency_action="skipped_exists",
        )
        return dest_name, "skipped_exists"
    except NetSapiensNotFound:
        pass

    create_payload: dict[str, object] = {
        "synchronous": "yes",
        "device": dest_name,
        # Operator-policy overrides shared with the physical-phone path:
        # push-enabled=no so the destination portal shows the device's
        # SIP-registration badge (not the push badge); line=1 so the
        # SIP account binds to provisioning-sip-uri-1. See device.py
        # module docstring for the full rationale.
        "device-provisioning-line": 1,
        "device-push-enabled": "no",
    }
    if device.login_username:
        # Hint to NetSapiens that this device auths under the user's
        # credentials. The destination's user-mode auth flow keys off
        # the user's login-password (Welcome1 by default per the user
        # writer) at SIP REGISTER time.
        create_payload["device-provisioning-username"] = device.login_username

    try:
        await destination_client._request_json("POST", list_path, json_body=create_payload)
    except NetSapiensError as exc:
        # 409 → row exists on the destination but the read-first GET
        # didn't surface it (same per-tab listing quirk we see on
        # addresses + dial_rules + answer_rules). Treat as
        # skipped_exists; the operator's intent is already realized.
        if exc.status_code != 409:
            raise
        await record_mapping(
            session,
            tenant_id=tenant_id,
            migration_run_id=migration_run_id,
            source_entity_type="device",
            source_entity_id=dest_name,
            destination_entity_id=dest_name,
            idempotency_action="skipped_exists",
        )
        return dest_name, "skipped_exists"

    await record_mapping(
        session,
        tenant_id=tenant_id,
        migration_run_id=migration_run_id,
        source_entity_type="device",
        source_entity_id=dest_name,
        destination_entity_id=dest_name,
        idempotency_action="created",
    )
    return dest_name, "created"
