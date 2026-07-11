"""Phase 3-MVP domain writer per Section 1 §1.2.1.

The first entity in the D5 topological write order. Creates the
destination domain so every later entity has a domain context.

Read-first idempotency (D4): GET the destination domain by name.
``createdomain`` carries only ``domain`` / ``reseller`` /
``description`` — it does NOT persist the captured domain config
(caller-ID, E911, dial policy, timezone, recording, …). So on BOTH
paths — fresh create and pre-existing — this writer ``PUT``s the
captured source config onto the destination domain and **re-reads to
confirm every sent field converged**. A non-converging field raises a
``MANUAL ACTION`` message naming it (explicit, never a silent gap).

Caller-ID and area-code are **inherit-only** at the domain level —
``PUT /domains/{d}`` returns 2xx but does not persist them in any
field-name form (probe-confirmed; the ``[*]`` sentinel = "inherit
from reseller"). They are surfaced as a non-fatal ``MANUAL ACTION``
warning (``domain_manual_action_warning``) rather than written.

Excluded from the captured-source config patch, by recon decision:
  - ``caller-id-*`` / ``area-code`` — not PUT-settable (see above).
  - ``limits-max-*`` / ``maxCallMinute`` — reseller licensing policy,
    owned by the *destination* reseller. Source ``0`` means "inherit",
    not "cap" (abc carries ``limits-max-call-queues=0`` while running
    4 queues) — importing it would import the wrong reseller's policy.
  - ``email-send-*`` — formerly excluded as "destination reseller's
    mail infrastructure"; now overridden via the operator-wide SMTP
    config (settings.smtp_*) so voicemail-to-email + portal
    notifications send through the operator's own Mailgun account
    instead of the destination reseller's default. See
    ``_patch_smtp_config``.
  - ``reseller`` / ``domain`` / ``dial-plan`` — identity / structural,
    correctly platform-specific.
  - runtime aggregates (``active-calls-*``, ``count-users-…``).
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.engine.netsapiens.client import NetSapiensClient
from app.engine.netsapiens.errors import NetSapiensNotFound
from app.engine.netsapiens.paths import domain_path, domains_path
from app.models.preflight_domain import PreflightDomain
from app.services.migration._helpers import poll_until_queryable, record_mapping
from app.services.migration._warnings import emit_warning
from app.services.migration.domain_portal_writer import (
    AtlantechPortalDomainWriter,
    PortalDomainWriteError,
)

# The ".myvoip" postscript convention used for the abc migration.
# NOTE: write_domain no longer calls this — the destination domain
# name is read from ``domain_mappings.destination_domain`` so each
# mapping can carry its own naming convention. Kept as a helper for
# display / validation.
_DESTINATION_SUFFIX = ".myvoip"

# NetSapiens v2 createdomain requires a ``reseller`` (empirically
# discovered — the spec's "domain-only" payload 404s). ``"~"`` means
# "my own reseller" and resolves against a reseller-scoped OAuth
# credential. See docs.ns-api.com/reference/createdomain.
_RESELLER_SELF = "~"

# Captured source attr → destination domain API field. Customer
# config patched + verified by write_domain. The caller-ID and
# area-code fields moved back here on 2026-05-30 — they were
# universally blocked on Atlantech but the operator's new MyVoip-1
# destination does accept the writes. Verify-and-warn (see
# _patch_domain_config) catches any silent drop without bailing the
# run.
_DOMAIN_FIELDS: tuple[tuple[str, str], ...] = (
    ("description", "description"),
    ("time_zone", "time-zone"),
    ("language_token", "language-token"),
    ("source_emergency_address_id", "emergency-address-id"),
    ("recording_configuration", "recording-configuration"),
    ("is_stir_enabled", "is-stir-enabled"),
    ("is_ivr_forward_change_blocked", "is-ivr-forward-change-blocked"),
    ("single_sign_on_enabled", "single-sign-on-enabled"),
    ("music_on_hold_enabled", "music-on-hold-enabled"),
    ("music_on_hold_randomized_enabled", "music-on-hold-randomized-enabled"),
    ("music_on_ring_enabled", "music-on-ring-enabled"),
    ("voicemail_user_control_enabled", "voicemail-user-control-enabled"),
    # Returned to write-attempt 2026-05-30 (operator migrated to
    # MyVoip-1 from Atlantech): caller-ID + area-code are settable
    # at the destination reseller's discretion. Drift → warning, not
    # fatal, so an Atlantech-style block degrades gracefully.
    ("caller_id_name", "caller-id-name"),
    ("caller_id_number", "caller-id-number"),
    ("caller_id_number_emergency", "caller-id-number-emergency"),
    ("area_code", "area-code"),
)

# Operator-policy overrides forced onto every migrated destination
# domain, regardless of source value. Live-surfaced 2026-05-30:
# operator wants Deepgram transcription on every domain on their
# MyVoip-1 platform, not whatever the source captured (often "no" or
# "google"). Applied AFTER the captured-source patch so they take
# precedence. Same shape as the device writer's _DEVICE_OVERRIDES.
_DOMAIN_OVERRIDES: dict[str, object] = {
    # 2026-06-01: API enum is title-cased "Deepgram" (operator-confirmed
    # from the destination's portal dropdown). Lowercase "deepgram"
    # silently reverted to "no" on the prior migration.
    "voicemail-transcription-enabled": "Deepgram",
}

# Captured source attr → API field for domain config the destination
# does NOT accept via PUT (probe-confirmed). dial-policy was live-
# verified reseller-locked on Atlantech (Permit All → US and Canada).
# Now that caller-ID + area-code + voicemail-transcription are write-
# attempted (verify-and-warn for the first two, override for the third),
# only dial-policy remains in this list.
_API_UNSETTABLE_FIELDS: tuple[tuple[str, str], ...] = (("dial_policy", "dial-policy"),)


def domain_manual_action_warning(source_domain: PreflightDomain) -> str | None:
    """Return a MANUAL ACTION warning if the source domain carries
    domain-level fields the destination won't persist via PUT.
    As of 2026-05-30 only dial-policy remains in this set (Atlantech-
    reseller-locked; the operator's MyVoip-1 reseller may behave
    differently — _patch_domain_config's verify-and-warn will catch
    silent rejection if it does).
    Returns None when there is nothing to flag."""
    pending = [
        f"{api}={getattr(source_domain, attr)!r}"
        for attr, api in _API_UNSETTABLE_FIELDS
        if getattr(source_domain, attr) not in (None, "", "[*]")
    ]
    if not pending:
        return None
    return (
        "domain: the following fields may be reseller-locked at the destination — "
        "the v2 API accepted prior PUTs (200 OK) but the value silently failed to "
        "persist on re-read (dial-policy on Atlantech: 'Permit All' → reseller-"
        "locked 'US and Canada'). "
        f"MANUAL ACTION: confirm {', '.join(pending)} in the destination portal's "
        "domain config."
    )


def compute_destination_domain_name(source_domain: str) -> str:
    """Map a source domain name to its destination name (§1.6)."""
    return f"{source_domain}{_DESTINATION_SUFFIX}"


def _norm(value: object) -> str:
    """Normalize a config value for comparison — numerics arrive as
    str OR int across endpoints (spec Gotcha #11)."""
    return "" if value is None else str(value).strip()


async def _patch_domain_config(
    *,
    destination_client: NetSapiensClient,
    dest_domain: str,
    source_domain: PreflightDomain,
    preferred_server_location: str | None = None,
    domain_portal_writer: AtlantechPortalDomainWriter | None = None,
    reseller: str | None = None,
) -> None:
    """PUT the captured source config + operator overrides onto the
    destination domain, then re-read and confirm every sent field
    converged.

    Drift downgraded from FATAL to per-field MANUAL ACTION warning
    on 2026-05-30 — same shape as the device writer's drift handling.
    The caller-ID + area-code fields are now write-attempted (was:
    pre-rejected via _API_UNSETTABLE_FIELDS) and a reseller-policy
    lock would otherwise bail every migration. Operator-policy
    overrides (_DOMAIN_OVERRIDES) and preferred_server_location are
    layered on top of the captured source values.

    When ``domain_portal_writer`` is supplied and drift is detected
    after the v2 PUT, the writer attempts to overwrite the drifted
    fields via the portal form (Atlantech reseller policy locks
    caller-id-* / area-code / emergency-address-id / etc. on the v2
    API but the portal UI sets them fine). The remaining drift after
    the portal-write attempt is what surfaces in the MANUAL ACTION
    warning.
    """
    sent: dict[str, object] = {}
    payload: dict[str, object] = {"synchronous": "yes"}
    for attr, api_field in _DOMAIN_FIELDS:
        value = getattr(source_domain, attr)
        if value is None:
            continue  # not captured — nothing to converge
        payload[api_field] = value
        sent[api_field] = value

    # Operator-policy overrides — applied AFTER source values so they
    # win. (e.g. voicemail-transcription-enabled=deepgram on every
    # destination domain regardless of what the source had.)
    for api_field, value in _DOMAIN_OVERRIDES.items():
        payload[api_field] = value
        sent[api_field] = value

    # Per-tenant outbound proxy mirrored at the domain level.
    # 2026-06-01: operator-confirmed the domain-level API field is the
    # SAME name as the device-level field —
    # ``device-provisioning-registration-core-server`` (not the
    # ``preferred-server-location`` we tried first; that name doesn't
    # exist in the API spec and the destination silently dropped it).
    if preferred_server_location:
        payload["device-provisioning-registration-core-server"] = preferred_server_location
        sent["device-provisioning-registration-core-server"] = preferred_server_location

    await destination_client._request_json("PUT", domain_path(dest_domain), json_body=payload)

    # Verify: a 2xx is not proof — re-read the domain detail.
    after = await destination_client._request_json("GET", domain_path(dest_domain))
    drifted = {
        api_field: (value, after.get(api_field))
        for api_field, value in sent.items()
        if _norm(value) != _norm(after.get(api_field))
    }

    # Portal-scraper recovery for reseller-locked fields (2026-06-02).
    # The v2 API accepts the PUT (200 OK) but Atlantech reseller policy
    # silently rejects caller-id-* / area-code / emergency-address-id /
    # voicemail-transcription / core-server. The portal UI sets them
    # fine, so replay the same edit via the portal form.
    portal_diag: dict[str, object] | None = None
    if drifted and domain_portal_writer is not None:
        try:
            portal_diag = await domain_portal_writer.patch_domain_config(
                destination_domain=dest_domain,
                fields={f: drifted[f][0] for f in drifted},
                reseller=reseller,
            )
        except PortalDomainWriteError as exc:
            emit_warning(
                f"domain {dest_domain}: portal-scraper recovery failed for "
                f"reseller-locked fields ({exc}). The v2-API PUT drift "
                f"below remains — MANUAL ACTION still required."
            )
        else:
            # Re-read to see what actually landed after the portal save.
            after = await destination_client._request_json("GET", domain_path(dest_domain))
            drifted = {
                api_field: (value, after.get(api_field))
                for api_field, value in sent.items()
                if _norm(value) != _norm(after.get(api_field))
            }

    # Portal v2 PUT (as reseller-admin via the JWT scraped from the
    # portal login response) diagnostic. Always surface the result so
    # 2xx-with-no-effect is visible (live 2026-06-02: PUT returned 2xx
    # but operator's manual values weren't overridden — need to see
    # WHAT the API actually returned, not just whether it was 2xx).
    if portal_diag is not None:
        v2_status = portal_diag.get("v2_status")
        jwt_present = portal_diag.get("jwt_present", False)
        if not jwt_present:
            emit_warning(
                f"domain {dest_domain}: portal v2-API recovery skipped — "
                f"no JWT captured from portal login. "
                f"body={portal_diag.get('v2_body_head')!r} "
                f"sent={portal_diag.get('mapped')}. v2-API PUT drift below "
                f"remains — MANUAL ACTION required."
            )
        else:
            emit_warning(
                f"domain {dest_domain}: portal v2-API recovery diag: "
                f"status={v2_status!r} body={portal_diag.get('v2_body_head')!r} "
                f"sent={portal_diag.get('mapped')}. v2-API PUT drift below "
                f"may remain (if fields didn't persist) — MANUAL ACTION "
                f"required for any field NOT in the second drift list."
            )

    if drifted:
        drift_strs = [
            f"{api_field} (sent={sent_val!r}, got={got_val!r})"
            for api_field, (sent_val, got_val) in drifted.items()
        ]
        # Downgraded from FATAL → WARNING 2026-05-30. Same shape as
        # the device writer's drift handling: a single reseller-locked
        # field shouldn't bail the entire run. Operator manually
        # reconciles the warned fields from the report.
        emit_warning(
            f"domain {dest_domain}: source config did not fully persist via PUT — "
            f"{'; '.join(drift_strs)}. MANUAL ACTION: set these fields by hand in the "
            f"destination portal's domain config."
        )


async def _patch_smtp_config(
    *,
    destination_client: NetSapiensClient,
    dest_domain: str,
    smtp_fields: dict[str, str] | None,
) -> str | None:
    """Apply the operator's SMTP override to the destination domain.

    Live-surfaced 2026-05-28: operator runs all customers through a
    single Mailgun account (no_reply@voicemail.my-voip.com) for
    voicemail-to-email + portal notifications. The destination
    reseller's default SMTP (e.g., Atlantech's VoIP@atlantech.net)
    isn't what we want sent from our customers' domains.

    ``smtp_fields`` is resolved by the orchestrator from the precedence
    chain "tenant settings if all 5 set → operator env vars if all 5
    set → None" (Phase 4-MVP 2026-05-29). None here means "not
    configured for this run" and this function no-ops. Five keys
    expected when non-None:
      - ``email-send-from-address``
      - ``email-send-smtp-hostname``
      - ``email-send-smtp-port``
      - ``email-send-smtp-username``
      - ``email-send-smtp-password``

    Returns a warning string when the verify re-read shows drift (so
    the operator knows the field didn't persist), None on success or
    no-op.
    """
    if not smtp_fields:
        return None  # not configured at tenant level OR operator level

    payload: dict[str, object] = {"synchronous": "yes", **smtp_fields}
    await destination_client._request_json("PUT", domain_path(dest_domain), json_body=payload)

    # Verify: re-read and confirm every sent field converged. SMTP
    # password is write-only on most APIs (empty on read-back), so we
    # only verify the 4 non-secret fields. A drift means the
    # destination silently dropped the value.
    after = await destination_client._request_json("GET", domain_path(dest_domain))
    verify_fields = {k: v for k, v in smtp_fields.items() if k != "email-send-smtp-password"}
    drift = [
        f"{api_field} (sent={value!r}, got={after.get(api_field)!r})"
        for api_field, value in verify_fields.items()
        if _norm(value) != _norm(after.get(api_field))
    ]
    if drift:
        return (
            f"domain {dest_domain}: SMTP override did not fully persist via PUT — "
            f"{'; '.join(drift)}. MANUAL ACTION: set these fields by hand in "
            "the destination portal's domain SMTP config."
        )
    return None


async def write_domain(
    *,
    session: AsyncSession,
    migration_run_id: UUID,
    tenant_id: UUID,
    source_domain: PreflightDomain,
    destination_domain_name: str,
    destination_client: NetSapiensClient,
    smtp_fields: dict[str, str] | None = None,
    preferred_server_location: str | None = None,
    domain_portal_writer: AtlantechPortalDomainWriter | None = None,
    reseller: str | None = None,
) -> tuple[str, str]:
    """Create (or find) the destination domain, then apply + verify
    the captured source config.

    Returns ``(destination_domain_name, action)`` — ``action`` is
    ``created`` for a fresh domain, ``patched_exists`` when it already
    existed. The config patch + re-read verification runs on both
    paths (``createdomain`` does not carry the config).

    ``destination_domain_name`` is supplied by the orchestrator from
    ``domain_mappings.destination_domain``.
    """
    source_name = source_domain.source_domain
    destination_domain = destination_domain_name

    try:
        await destination_client._request_json("GET", domain_path(destination_domain))
        created = False
    except NetSapiensNotFound:
        # NetSapiens v2 createdomain — ``reseller`` is required
        # (empirically; a domain-only payload 404s). ``synchronous:
        # "yes"`` flips the create from 202-async to 200-sync.
        #
        # 2026-06-01: include caller-id-*, area-code, email-send-from-
        # address, voicemail-transcription-enabled, and the operator's
        # preferred-server in the CREATE payload too. The v2 API
        # accepts these on POST but silently drops them on subsequent
        # PUTs (operator-confirmed via direct curl). For fresh domains
        # this means the values land cleanly at create time; for
        # existing domains the PUT still no-ops and the operator has
        # to set them by hand (no API path exists for after-create
        # updates of these specific fields).
        create_payload: dict[str, object] = {
            "domain": destination_domain,
            "reseller": _RESELLER_SELF,
            "synchronous": "yes",
            "description": source_domain.description or destination_domain,
        }
        # Source-captured fields that the PUT path can't touch.
        for attr, api_field in _DOMAIN_FIELDS:
            value = getattr(source_domain, attr, None)
            if value is None or value == "":
                continue
            create_payload[api_field] = value
        # Operator overrides (Deepgram + anything else in _DOMAIN_OVERRIDES).
        for api_field, value in _DOMAIN_OVERRIDES.items():
            create_payload[api_field] = value
        # Per-tenant preferred SIP edge.
        if preferred_server_location:
            create_payload["device-provisioning-registration-core-server"] = (
                preferred_server_location
            )
        # Per-tenant SMTP (5 fields) — same dict the SMTP patch uses.
        if smtp_fields:
            for k, v in smtp_fields.items():
                create_payload[k] = v
        await destination_client._request_json(
            "POST",
            domains_path(),
            json_body=create_payload,
        )
        # D7 forced-sync defense-in-depth.
        await poll_until_queryable(destination_client, domain_path(destination_domain))
        created = True

    # Whether we just created the domain or it already existed, run
    # the patch + re-read verify. For freshly-created domains the
    # patch is a no-op for the fields already supplied at create
    # time; the verify still catches drift on the other fields.
    await _patch_domain_config(
        destination_client=destination_client,
        dest_domain=destination_domain,
        source_domain=source_domain,
        preferred_server_location=preferred_server_location,
        domain_portal_writer=domain_portal_writer,
        reseller=reseller,
    )

    # Operator's SMTP override (live-surfaced 2026-05-28). When
    # settings.smtp_* are configured, overwrite the destination
    # reseller's default mail config with the operator's Mailgun. No-op
    # when not configured. Drift surfaces as a MANUAL ACTION warning
    # propagated via emit_warning — does NOT bail the migration (the
    # rest of the domain is fine; SMTP can be set by hand).
    smtp_drift = await _patch_smtp_config(
        destination_client=destination_client,
        dest_domain=destination_domain,
        smtp_fields=smtp_fields,
    )
    if smtp_drift:
        emit_warning(smtp_drift)
    elif smtp_fields is None and created:
        # Live-surfaced 2026-06-01 on 4speedon50: the per-tenant SMTP
        # password field was unset, so the orchestrator's precedence
        # chain returned None and _patch_smtp_config silently no-op'd.
        # Result: the fresh destination domain inherited the reseller's
        # default mail sender (Atlantech's voip@atlantech.net rather
        # than the operator's no_reply@voicemail.my-voip.com), with no
        # warning to flag the silent skip. Warn explicitly so the
        # operator catches the misconfiguration before it ships
        # voicemail-to-email under the wrong From address.
        emit_warning(
            f"domain {destination_domain}: no SMTP override applied — neither "
            "the per-tenant Settings nor the operator env vars have all 5 "
            "email-send-* fields set (from-address, hostname, port, username, "
            "password). The destination reseller's default mail config will "
            "be used for voicemail-to-email and portal notifications. MANUAL "
            "ACTION: populate the missing SMTP field(s) on the Settings page "
            "and re-run, OR set email-send-from-address by hand on the "
            "destination domain."
        )

    action = "created" if created else "patched_exists"

    await record_mapping(
        session,
        tenant_id=tenant_id,
        migration_run_id=migration_run_id,
        source_entity_type="domain",
        source_entity_id=source_name,
        destination_entity_id=destination_domain,
        idempotency_action=action,
    )
    return destination_domain, action
