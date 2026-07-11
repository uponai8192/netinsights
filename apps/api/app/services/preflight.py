"""Preflight orchestration — capture source-platform configuration.

Phase 2-i: synchronous capture of Domain + Address records for one mapping.
Phase 2-ii extends with Time Frames (+ nested Time Ranges), Phone Numbers,
and Dial Rules.

Subsequent sub-phases extend further by adding capture steps for devices
and users (the dependency chain).

Tenant scoping comes from ``current_tenant_id_var`` (set by the route's
auth dependency). Service-layer queries against TenantMixin models
auto-filter via the ``do_orm_execute`` listener.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import redis.asyncio as redis_async
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.tenant_context import current_tenant_id_var
from app.engine.netsapiens import (
    Address as NSAddress,
)
from app.engine.netsapiens import (
    AnswerRule as NSAnswerRule,
)
from app.engine.netsapiens import (
    AutoAttendant as NSAutoAttendant,
)
from app.engine.netsapiens import (
    AutoAttendantDetail as NSAutoAttendantDetail,
)
from app.engine.netsapiens import (
    CallQueue as NSCallQueue,
)
from app.engine.netsapiens import (
    CallQueueAgent as NSCallQueueAgent,
)
from app.engine.netsapiens import (
    DialRule as NSDialRule,
)
from app.engine.netsapiens import (
    Domain as NSDomain,
)
from app.engine.netsapiens import (
    NetSapiensClient,
    NetSapiensError,
    NetSapiensNotFound,
)
from app.engine.netsapiens import (
    Phone as NSPhone,
)
from app.engine.netsapiens import (
    PhoneNumber as NSPhoneNumber,
)
from app.engine.netsapiens import (
    TimeFrameAlways as NSTimeFrameAlways,
)
from app.engine.netsapiens import (
    TimeFrameDaysOfWeek as NSTimeFrameDaysOfWeek,
)
from app.engine.netsapiens import (
    TimeFrameDaysOfWeekEntry as NSTimeFrameDaysOfWeekEntry,
)
from app.engine.netsapiens import (
    TimeFrameSpecificDates as NSTimeFrameSpecificDates,
)
from app.engine.netsapiens import (
    User as NSUser,
)
from app.engine.netsapiens import (
    UserDevice as NSUserDevice,
)
from app.models._endpoint_types import (
    ACROBITS_SOFTPHONE,
    HARDWARE_VENDOR_ALLOWLIST,
    NETSAPIENS_MOBILE_ANDROID,
    NETSAPIENS_MOBILE_IOS,
    PHYSICAL_PHONE_ACTIVE,
    PHYSICAL_PHONE_GHOST,
    PHYSICAL_PHONE_INACTIVE,
    UNKNOWN_ENDPOINT,
)
from app.models.domain_mapping import DomainMapping
from app.models.preflight_address import PreflightAddress
from app.models.preflight_address_reference import PreflightAddressReference
from app.models.preflight_auto_attendant import PreflightAutoAttendant
from app.models.preflight_auto_attendant_menu_node import PreflightAutoAttendantMenuNode
from app.models.preflight_call_queue import PreflightCallQueue
from app.models.preflight_call_queue_agent import PreflightCallQueueAgent
from app.models.preflight_dial_rule import PreflightDialRule
from app.models.preflight_domain import PreflightDomain
from app.models.preflight_phone import PreflightPhone
from app.models.preflight_phone_number import PreflightPhoneNumber
from app.models.preflight_run import PreflightRun
from app.models.preflight_time_frame import PreflightTimeFrame
from app.models.preflight_time_frame_days_of_week import PreflightTimeFrameDaysOfWeek
from app.models.preflight_user import PreflightUser
from app.models.preflight_user_answer_rule import PreflightUserAnswerRule
from app.models.preflight_user_device import PreflightUserDevice
from app.services.encryption import encrypt_row_fields

log = logging.getLogger(__name__)


class PreflightMappingNotFound(Exception):
    """Mapping does not exist in this tenant."""


class PreflightMappingMisconfigured(Exception):
    """Mapping exists but lacks a source_credential_id (preflight can't run)."""


def _stringify(value: Any) -> str | None:
    """Coerce a polymorphic user-input field to its TEXT-column representation.

    NetSapiens returns user-input fields in whatever JSON type the
    original input used — numeric extensions arrive as ``int``, named
    targets as ``str``, substitution tokens as ``str``. DB columns are
    all TEXT; we normalize at the write boundary so downstream queries
    don't have to care.

    Accepts ``Any`` for permissiveness. ``int`` (most common) and
    ``float`` (timestamps/durations if NetSapiens ever returns them) both
    stringify cleanly. ``bool`` is unexpected — NetSapiens returns
    ``"yes"``/``"no"`` as strings, never JSON booleans — but if one ever
    leaks through, ``str(True) == "True"`` would be wrong shape; revisit
    here if that ever surfaces.

    See HANDOFF.md "Polymorphic user-input fields."
    """
    if value is None:
        return None
    return str(value)


# Strict regex for dial-rule match-to-uri values that reference a DID.
# NetSapiens dial-rule match-to-uri values typically encode the destination
# DID as ``{e164_digits}_{routing_type}_...``. We extract a DID only when
# the match looks like an E.164 number (10-15 digits) followed by an
# underscore. Anything else — wildcards, SIP URIs, emergency chains,
# platform defaults — yields None.
#
# Why strict: a loose parser would extract spurious DIDs out of every
# platform-default rule (``Emerg*``, ``sip:911@*``, ``*``) and bury real
# misalignment warnings under noise. The cost of false negatives (some
# legitimate DID-referencing rule whose match value uses an exotic shape
# we don't recognize) is much lower than the cost of false positives.
_DID_PREFIX_RE = re.compile(r"^(\d{10,15})_")


def _extract_did_from_match_to_uri(value: str | int | None) -> str | None:
    """Pull a leading E.164 DID out of a dial-rule match-to-uri value.

    Returns the DID string if the value starts with 10-15 digits followed
    by an underscore. Returns None otherwise.

    The field is polymorphic (``str | int | None``); a pure ``int`` like
    ``100`` stringifies to ``"100"`` which has no underscore and yields
    None — preserving the strict-helper contract that the warning channel
    stays quiet on values that aren't a `{DID}_{routing-type}` reference.

    Pure function. No side effects. Easy to unit-test.
    """
    if value is None:
        return None
    text = str(value)
    if not text:
        return None
    m = _DID_PREFIX_RE.match(text)
    if m is None:
        return None
    return m.group(1)


# ----- Phase 2-iii: user-variant dispatcher + warning helper -----------------


def classify_user(raw: dict) -> str:
    """Dispatch a raw /users record to a variant string.

    Normalization collapses ``None`` (key missing or JSON null), empty
    string, and whitespace-wrapped values to the ``"standard"`` variant.
    The four known non-empty service-codes dispatch to their named
    variant; anything else falls through to ``"unknown"`` (the escape
    hatch that fires the ``UNKNOWN_SERVICE_CODE`` warning).

    See HANDOFF.md "classify_user normalization pattern."

    Returns one of: ``"standard"``, ``"auto_attendant"``,
    ``"queue_or_park"``, ``"time_of_day"``, ``"unknown"``.
    """
    service_code = (raw.get("service-code") or "").strip()
    return {
        "": "standard",
        "system-aa": "auto_attendant",
        "system-queue": "queue_or_park",
        "system-tod": "time_of_day",
    }.get(service_code, "unknown")


_DESTINATION_WRITABLE_BY_VARIANT: dict[str, bool] = {
    "standard": True,
    # Phase 3 dispatch enabled after 2-iii.5; flip
    # is_destination_writable pending Phase 3 AA write implementation.
    "auto_attendant": False,
    # 2026-06-22 operator-confirmed on 24-7fireprotection: source users
    # with service-code='system-queue' (classify_variant='queue_or_park')
    # are the backing user records for call queues / park slots — NOT
    # standalone users. When write_call_queue runs at WRITE_ORDER step
    # 10 the destination auto-generates a backing user at the queue's
    # extension. A separate write_user POST for the same extension
    # collides: NetSapiens accepts both records but the LATER one
    # (the user write) loses to the queue's auto-gen and ends up in
    # "Setup Required" state with no extension. Treat these as
    # not-writable; the queue writer owns the backing user.
    "queue_or_park": False,
    "time_of_day": False,  # destination auto-creates from parent DID
    "unknown": False,  # defensive default + warning emission
}


def _writability_for(variant: str) -> bool:
    return _DESTINATION_WRITABLE_BY_VARIANT[variant]


# ----- Phase 2-iii.5: auto-attendant menu-tree recursion ---------------------

# Set of ``destination-application`` values that the menu-tree walker
# interprets as "recurse into a child AA node." Today the only known
# recursion-triggering value is ``"to-attendant"`` (provisional per
# Section 1 D11 — not yet empirically confirmed on Viirtue, but
# documented in the v45 spec as the chain-to-another-AA application).
#
# Update protocol (R2-L10): when a new recursion-triggering
# destination-application value surfaces in the wild — either from a
# cross-domain probe or a production capture — add it here. The walker
# treats anything NOT in this set as a leaf-options-only destination
# (to-user, to-queue, sip:, etc.), which becomes a recorded option on
# the current node rather than a child fetch.
_KNOWN_AUTO_ATTENDANT_RECURSION_TRIGGERS: set[str] = {"to-attendant"}


class _AATreeFetchFailed(Exception):
    """One AA menu-tree node fetch failed in a non-recoverable way.

    Raised by ``_fetch_auto_attendant_tree`` when the HTTP fetch for a
    single tree node hits a transport-level failure (network error, 5xx,
    timeout). Bubbles up to ``start_run`` which translates it into a
    ``AA_TREE_FETCH_FAILED`` warning + partial-tree commit (Cat F).

    NOT raised for the expected non-failure cases below — those are
    handled inline by the walker and emit their own typed warnings:
      - 404 Not Found on a child node (warning: AA_TREE_CHILD_NOT_FOUND)
      - Cycle detected via visited-set (warning: AA_TREE_CYCLE_DETECTED)
      - Depth-limit exceeded (warning: AA_TREE_DEPTH_LIMIT_EXCEEDED)
    """


# ----- Phase 2-iv: device-endpoint dispatcher --------------------------------


# Generic softphone-vendor UA substrings (case-insensitive). Anything
# matching these gets bucketed under ``ACROBITS_SOFTPHONE`` — the
# semantic label is imperfect (a Bria phone isn't an Acrobits phone)
# but the writer treatment is identical (user-mode auth, no device
# SIP creds), so the bucket is the right one for routing through the
# Phase 3 writer until a future ``USER_MODE_SOFTPHONE`` type is
# introduced. Captured 2026-05-28 from 24-7fireprotection migration:
# operator runs Acrobits desktop + several other softphone vendors,
# all of which were falling into UNKNOWN_ENDPOINT and getting skipped.
_SOFTPHONE_VENDOR_ALLOWLIST: tuple[str, ...] = (
    "acrobits",
    "groundwire",  # Acrobits-derived
    "cloudphone",  # Acrobits-derived
    "cloudsoftphone",  # Acrobits SDK
    "netsapiens",  # NetSapiens-branded mobile/desktop apps
    "snapmobile",  # NetSapiens app
    "snapdesktop",  # NetSapiens app
    "bria",
    "x-lite",
    "xlite",
    "microsip",
    "linphone",
    "zoiper",
    "gswave",  # Grandstream Wave softphone
    "softphone",  # generic last-resort substring
)


def classify_device_endpoint(
    device: str | None,
    mac: str | None,
    ua: str | None,
    reg_state: str | None,
    login_username: str | None = None,
) -> str:
    """Dispatch a /users/{ext}/devices record to a known variant.

    Precedence (Section 1 D3 + 2026-05-28 extension):
      1. Acrobits / generic softphone UA substring → acrobits_softphone
         (wins over hardware scan; softphone UAs occasionally co-occur
         with hardware-shaped substrings via embedded SDK strings).
      2. Hardware vendor substring (case-insensitive, allowlist):
         - MAC populated + registered → physical_phone_active
         - MAC populated + not registered → physical_phone_inactive
         - MAC null (regardless of reg_state) → physical_phone_ghost
      3. iOS marker ("ios" or "iphone") → netsapiens_mobile_ios
      4. Android marker → netsapiens_mobile_android
      5. Fallback (2026-05-28): no UA match + MAC null +
         login_username set → acrobits_softphone (generic user-mode
         bucket). Catches the long tail of operator-specific softphone
         clients whose UAs don't match any allowlist but follow the
         user-credential-auth pattern (no device SIP password).
      6. Escape hatch → unknown_endpoint

    The ``device`` argument is unused in classification (suffix is
    identity-only per Discipline 7); kept on the signature for symmetry
    with the source record's identity tuple.

    Returns a value from ENDPOINT_TYPES.
    """
    _ = device  # explicit unused — suffix is identity-only (Discipline 7)
    rs = (reg_state or "").strip().lower()
    is_registered = rs == "registered"
    ua_lower = (ua or "").strip().lower()

    # Precedence 1: known softphone vendor (Acrobits + variants + common
    # third-party softphones). Wins over hardware-vendor scan because
    # some softphone UAs include vendor strings via embedded SDK names.
    if ua_lower and any(v in ua_lower for v in _SOFTPHONE_VENDOR_ALLOWLIST):
        return ACROBITS_SOFTPHONE

    # Precedence 2: Hardware vendor (case-insensitive substring)
    if any(v in ua_lower for v in HARDWARE_VENDOR_ALLOWLIST):
        if mac:
            return PHYSICAL_PHONE_ACTIVE if is_registered else PHYSICAL_PHONE_INACTIVE
        # MAC null: ghost regardless of reg_state (MAC presence is the
        # primary distinguisher per Section 1 final lock).
        return PHYSICAL_PHONE_GHOST

    # Precedence 3: NetSapiens built-in mobile (platform markers)
    if "ios" in ua_lower or "iphone" in ua_lower:
        return NETSAPIENS_MOBILE_IOS
    if "android" in ua_lower:
        return NETSAPIENS_MOBILE_ANDROID

    # Precedence 5 (2026-05-28): fallback for unrecognized-UA user-mode
    # devices. Heuristic: no MAC + has login_username + has SOME UA →
    # the source operator registered a softphone client that we don't
    # have an allowlist entry for. Bucket as acrobits_softphone so the
    # writer creates a user-mode device record. False-positive risk is
    # low — physical phones always have a MAC. False-negatives still
    # land as unknown_endpoint and get skipped (current behavior).
    if not mac and login_username and ua_lower:
        return ACROBITS_SOFTPHONE

    # Precedence 6: Escape hatch — fires UNKNOWN_ENDPOINT_USER_AGENT
    # warning at the service-layer when the row is captured.
    return UNKNOWN_ENDPOINT


# Phase 3 writeback hint per Section 1 D4 + Section 3 §3.3. Physical
# phones (active or inactive) are the only writeback targets; ghost
# records, softphones, mobile clients, and unknowns are skipped (each
# class has out-of-band provisioning, manual user action, or human-
# triage requirements).
_WRITABLE_BY_ENDPOINT_TYPE: dict[str, bool] = {
    PHYSICAL_PHONE_ACTIVE: True,
    PHYSICAL_PHONE_INACTIVE: True,
    PHYSICAL_PHONE_GHOST: False,
    # Softphone / mobile-app variants flipped to True on 2026-05-28
    # after the 24-7fireprotection live-fire: these clients use
    # user-credential auth (no device SIP password) and need a device
    # record on the destination for SIP REGISTER to land. The device
    # writer dispatches to the user-mode branch when the variant is
    # one of these (see services/migration/device.py).
    ACROBITS_SOFTPHONE: True,
    NETSAPIENS_MOBILE_IOS: True,
    NETSAPIENS_MOBILE_ANDROID: True,
    UNKNOWN_ENDPOINT: False,
}


def is_user_mode_device(variant: str) -> bool:
    """True for endpoint variants that authenticate via user credentials
    (no device-level SIP password) rather than a per-device SIP secret.

    Used by the Phase 3 device writer to dispatch to the slim
    user-mode POST payload instead of the physical-phone writer path
    (which decrypts a per-device SIP password + sets MAC/model/SRTP
    etc.). Live-surfaced 2026-05-28: Acrobits / NetSapiens mobile /
    other softphone clients all share this auth pattern."""
    return variant in (ACROBITS_SOFTPHONE, NETSAPIENS_MOBILE_IOS, NETSAPIENS_MOBILE_ANDROID)


def _writability_for_device_endpoint(variant: str) -> bool:
    return _WRITABLE_BY_ENDPOINT_TYPE[variant]


def _emit_warning(
    warnings: list[dict[str, Any]],
    *,
    warning_code: str,
    entity_type: str,
    entity_id: str | None,
    message: str,
    raw_response: dict[str, Any],
    severity: str = "warning",
) -> None:
    """Append a warning to the run-scoped warnings list in the locked
    Phase 2-iii shape.

    All Phase 2-iii alignment warnings (+ the migrated 2-ii dial-rule
    warning) use this helper. Shape per Section 3.5:
        {warning_code, severity, entity_type, entity_id, message, raw_response}

    ``severity`` defaults to ``"warning"`` for backward compatibility with
    all existing call sites. Phase 2-iv.2 introduces ``severity="info"``
    for non-error-class signals (e.g. DUPLICATE_ADDRESS_RECORDED). The
    Phase 2-iv warning catalog labelled some warnings as info-class in
    spec but emitted them with the hardcoded "warning" severity; that
    spec/code divergence is intentionally NOT cleaned up here (out of
    scope for 2-iv.2; banked in HANDOFF.md for a future hygiene pass).
    """
    warnings.append(
        {
            "warning_code": warning_code,
            "severity": severity,
            "entity_type": entity_type,
            "entity_id": entity_id,
            "message": message,
            "raw_response": raw_response,
        }
    )


# ----- Phase 2-iii: PreflightRunCapture dataclass ----------------------------


@dataclass(slots=True)
class PreflightRunCapture:
    """Bundled return shape for ``get_run_with_details``.

    Replaces the 12-tuple from prior sub-phases per Section 6.1.2.
    Future sub-phases add fields here rather than growing tuples.
    """

    run: PreflightRun | None
    domain: PreflightDomain | None
    addresses: list[PreflightAddress] = field(default_factory=list)
    time_frames: list[PreflightTimeFrame] = field(default_factory=list)
    days_of_week_entries: list[PreflightTimeFrameDaysOfWeek] = field(default_factory=list)
    phone_numbers: list[PreflightPhoneNumber] = field(default_factory=list)
    dial_rules: list[PreflightDialRule] = field(default_factory=list)
    # Phase 2-iii additions
    users: list[PreflightUser] = field(default_factory=list)
    user_answer_rules: list[PreflightUserAnswerRule] = field(default_factory=list)
    auto_attendants: list[PreflightAutoAttendant] = field(default_factory=list)
    call_queues: list[PreflightCallQueue] = field(default_factory=list)
    call_queue_agents: list[PreflightCallQueueAgent] = field(default_factory=list)
    # Phase 2-iv additions
    phones: list[PreflightPhone] = field(default_factory=list)
    user_devices: list[PreflightUserDevice] = field(default_factory=list)
    # Phase 2-iv.2 additions
    address_references: list[PreflightAddressReference] = field(default_factory=list)
    # Phase 2-iii.5 additions (chronologically last on main even though
    # the sub-phase id sorts earlier than 2-iv.2). See §3.6.1.
    auto_attendant_menu_nodes: list[PreflightAutoAttendantMenuNode] = field(default_factory=list)


async def _load_mapping(session: AsyncSession, mapping_id: UUID) -> DomainMapping | None:
    """Tenant-filtered fetch via the do_orm_execute listener."""
    return await session.scalar(
        select(DomainMapping).where(
            DomainMapping.id == mapping_id,
            DomainMapping.deleted_at.is_(None),
        )
    )


def _domain_to_row(
    run: PreflightRun,
    tenant_id: UUID,
    domain: NSDomain,
) -> PreflightDomain:
    """Translate a NetSapiens Domain Pydantic model into a PreflightDomain row.

    Note on caller_id_name/number columns: NetSapiens returns these as
    ``str | int`` (digit-only numbers come through as int in the probe data).
    We coerce to str via the module-level ``_stringify`` helper so the
    DB column type is consistent.
    """
    return PreflightDomain(
        tenant_id=tenant_id,
        preflight_run_id=run.id,
        source_domain=domain.domain,
        reseller=domain.reseller,
        description=domain.description,
        email_send_from_address=domain.email_send_from_address,
        domain_type=domain.domain_type,
        is_domain_locked=domain.is_domain_locked,
        single_sign_on_enabled=domain.single_sign_on_enabled,
        dial_policy=domain.dial_policy,
        language_token=domain.language_token,
        time_zone=domain.time_zone,
        area_code=domain.area_code,
        caller_id_name=_stringify(domain.caller_id_name),
        caller_id_number=_stringify(domain.caller_id_number),
        caller_id_number_emergency=_stringify(domain.caller_id_number_emergency),
        music_on_hold_enabled=domain.music_on_hold_enabled,
        music_on_hold_randomized_enabled=domain.music_on_hold_randomized_enabled,
        voicemail_transcription_enabled=domain.voicemail_transcription_enabled,
        voicemail_user_control_enabled=domain.voicemail_user_control_enabled,
        limits_max_users=domain.limits_max_users,
        limits_max_departments=domain.limits_max_departments,
        limits_max_sites=domain.limits_max_sites,
        limits_max_auto_attendants=domain.limits_max_auto_attendants,
        limits_max_call_queues=domain.limits_max_call_queues,
        limits_max_conferences=domain.limits_max_conferences,
        limits_max_active_calls_total=domain.limits_max_active_calls_total,
        limits_max_active_calls_offnet=domain.limits_max_active_calls_offnet,
        limits_max_fax_accounts=domain.limits_max_fax_accounts,
        max_call_minute=domain.max_call_minute,
        recording_configuration=domain.recording_configuration,
        is_stir_enabled=domain.is_stir_enabled,
        is_ivr_forward_change_blocked=domain.is_ivr_forward_change_blocked,
        music_on_ring_enabled=domain.music_on_ring_enabled,
        source_emergency_address_id=domain.emergency_address_id,
        raw_response=domain.raw,
    )


def _address_to_row(
    run: PreflightRun,
    domain_row: PreflightDomain,
    tenant_id: UUID,
    address: NSAddress,
) -> PreflightAddress:
    # Phase 2-iv.2 D2: scope is no longer derived at the model layer.
    # Scope becomes authoritative in preflight_address_reference (Phase
    # 2-iv.2 derivation pass). preflight_address.scope is written NULL
    # by new captures; explicit NULL signals to Phase 3 read-side
    # consumers that the column is unauthoritative. Old captured runs
    # retain their scope values for Phase 3 data archaeology. Migration
    # 015 ALTERed the column to NULL-allowed.
    #
    # source_user_id stores address.user verbatim: one of three sentinel
    # shapes per Section 1 D10 — "*" (domain-default), "<ext>" (user-
    # or device-scope override; structurally identical), or
    # "address_endpoint" (caller_id register entry). Downstream derivation
    # in _derive_address_references reads this column directly without
    # re-deriving.
    #
    # String length: observed source-data value distribution per
    # probe_show_all_field_shapes.py spans 1-16 characters across all
    # sentinel + ext shapes. No DB column-length concern; existing
    # VARCHAR (unbounded) handles all observed shapes.
    return PreflightAddress(
        tenant_id=tenant_id,
        preflight_run_id=run.id,
        preflight_domain_id=domain_row.id,
        source_emergency_address_id=address.emergency_address_id,
        scope=None,  # Phase 2-iv.2 D2: scope demoted to NULL-allowed
        source_user_id=address.user,  # verbatim ("*", "<ext>", or "address_endpoint")
        is_domain_default=address.domain_default,
        address_name=address.address_name,
        caller_name=address.caller_name,
        address_line_1=address.address_line_1,
        address_line_2=address.address_line_2,
        address_city=address.address_city,
        address_state_province_abbreviation=address.address_state_province_abbreviation,
        address_postal_code=address.address_postal_code,
        address_country_abbreviation=address.address_country_abbreviation,
        address_location_description=address.address_location_description,
        carrier=address.carrier,
        ip_address_public=address.ip_address_public,
        address_formatted_pidflo=address.address_formatted_pidflo,
        address_formatted_pretty=address.address_formatted_pretty,
        raw_response=address.raw,
    )


def _time_frame_to_row(
    run: PreflightRun,
    domain_row: PreflightDomain,
    tenant_id: UUID,
    time_frame: NSTimeFrameAlways | NSTimeFrameDaysOfWeek | NSTimeFrameSpecificDates,
) -> PreflightTimeFrame:
    """Translate any TimeFrame variant into a parent row.

    The structured columns are the same across ``always``,
    ``days-of-week``, and ``specific-dates`` — what differs is
    whether child rows accompany the parent (only days-of-week has
    them today). The specific-dates variant's date-array fields
    survive in ``raw_response`` for the migration writer to consume
    when its schema lands.
    """
    # ``end_on`` comes from different sources per variant:
    #   - TimeFrameDaysOfWeek: declared str|None field.
    #   - TimeFrameAlways: absent (getattr default None).
    #   - TimeFrameSpecificDates: extra='allow' bucket — arrives as
    #     the raw API type (live-surfaced on fontainmechanical.com.mv
    #     2026-05-26: NetSapiens emits an INT YYYYMMDD like 20260102
    #     for date-anchored frames). The ORM column is VARCHAR, so
    #     coerce to str at the row boundary — preserves the value
    #     losslessly while satisfying the DB type contract.
    end_on_raw = getattr(time_frame, "end_on", None)
    end_on = str(end_on_raw) if end_on_raw is not None else None
    return PreflightTimeFrame(
        tenant_id=tenant_id,
        preflight_run_id=run.id,
        preflight_domain_id=domain_row.id,
        source_domain=domain_row.source_domain,
        timeframe_name=time_frame.timeframe_name,
        timeframe_type=time_frame.timeframe_type,
        timeframe_id=time_frame.timeframe_id,
        user=time_frame.user,
        end_on=end_on,
        raw_response=time_frame.raw,
    )


def _days_of_week_entry_to_row(
    run: PreflightRun,
    frame_row: PreflightTimeFrame,
    tenant_id: UUID,
    entry: NSTimeFrameDaysOfWeekEntry,
) -> PreflightTimeFrameDaysOfWeek:
    return PreflightTimeFrameDaysOfWeek(
        tenant_id=tenant_id,
        preflight_run_id=run.id,
        preflight_time_frame_id=frame_row.id,
        source_timeframe_id=entry.timeframe_id,
        domain=entry.domain,
        ordinal_order=entry.ordinal_order,
        timeframe_weekly_sunday_begin_time_1=entry.timeframe_weekly_sunday_begin_time_1,
        timeframe_weekly_sunday_end_time_1=entry.timeframe_weekly_sunday_end_time_1,
        timeframe_weekly_sunday_begin_time_2=entry.timeframe_weekly_sunday_begin_time_2,
        timeframe_weekly_sunday_end_time_2=entry.timeframe_weekly_sunday_end_time_2,
        timeframe_weekly_monday_begin_time_1=entry.timeframe_weekly_monday_begin_time_1,
        timeframe_weekly_monday_end_time_1=entry.timeframe_weekly_monday_end_time_1,
        timeframe_weekly_monday_begin_time_2=entry.timeframe_weekly_monday_begin_time_2,
        timeframe_weekly_monday_end_time_2=entry.timeframe_weekly_monday_end_time_2,
        timeframe_weekly_tuesday_begin_time_1=entry.timeframe_weekly_tuesday_begin_time_1,
        timeframe_weekly_tuesday_end_time_1=entry.timeframe_weekly_tuesday_end_time_1,
        timeframe_weekly_tuesday_begin_time_2=entry.timeframe_weekly_tuesday_begin_time_2,
        timeframe_weekly_tuesday_end_time_2=entry.timeframe_weekly_tuesday_end_time_2,
        timeframe_weekly_wednesday_begin_time_1=entry.timeframe_weekly_wednesday_begin_time_1,
        timeframe_weekly_wednesday_end_time_1=entry.timeframe_weekly_wednesday_end_time_1,
        timeframe_weekly_wednesday_begin_time_2=entry.timeframe_weekly_wednesday_begin_time_2,
        timeframe_weekly_wednesday_end_time_2=entry.timeframe_weekly_wednesday_end_time_2,
        timeframe_weekly_thursday_begin_time_1=entry.timeframe_weekly_thursday_begin_time_1,
        timeframe_weekly_thursday_end_time_1=entry.timeframe_weekly_thursday_end_time_1,
        timeframe_weekly_thursday_begin_time_2=entry.timeframe_weekly_thursday_begin_time_2,
        timeframe_weekly_thursday_end_time_2=entry.timeframe_weekly_thursday_end_time_2,
        timeframe_weekly_friday_begin_time_1=entry.timeframe_weekly_friday_begin_time_1,
        timeframe_weekly_friday_end_time_1=entry.timeframe_weekly_friday_end_time_1,
        timeframe_weekly_friday_begin_time_2=entry.timeframe_weekly_friday_begin_time_2,
        timeframe_weekly_friday_end_time_2=entry.timeframe_weekly_friday_end_time_2,
        timeframe_weekly_saturday_begin_time_1=entry.timeframe_weekly_saturday_begin_time_1,
        timeframe_weekly_saturday_end_time_1=entry.timeframe_weekly_saturday_end_time_1,
        timeframe_weekly_saturday_begin_time_2=entry.timeframe_weekly_saturday_begin_time_2,
        timeframe_weekly_saturday_end_time_2=entry.timeframe_weekly_saturday_end_time_2,
        timeframe_recurrence_begin_date=entry.timeframe_recurrence_begin_date,
        timeframe_recurrence_type=entry.timeframe_recurrence_type,
        timeframe_recurrence_custom_interval_count=entry.timeframe_recurrence_custom_interval_count,
        timeframe_recurrence_custom_interval=entry.timeframe_recurrence_custom_interval,
        timeframe_recurrence_custom_interval_option=(
            entry.timeframe_recurrence_custom_interval_option
        ),
        timeframe_recurrence_end_option=entry.timeframe_recurrence_end_option,
        timeframe_recurrence_end_date=entry.timeframe_recurrence_end_date,
        timeframe_expiry_datetime=entry.timeframe_expiry_datetime,
        timeframe_next_observance_datetime=entry.timeframe_next_observance_datetime,
        raw_response=entry.raw,
    )


def _phone_number_to_row(
    run: PreflightRun,
    domain_row: PreflightDomain,
    tenant_id: UUID,
    phone_number: NSPhoneNumber,
) -> PreflightPhoneNumber:
    return PreflightPhoneNumber(
        tenant_id=tenant_id,
        preflight_run_id=run.id,
        preflight_domain_id=domain_row.id,
        source_domain=domain_row.source_domain,
        phonenumber=phone_number.phonenumber,
        # Polymorphic user-input fields — stringify at write boundary.
        dest_user=_stringify(phone_number.dest_user),
        dest_type=phone_number.dest_type,
        dial_policy=phone_number.dial_policy,
        dial_translation=_stringify(phone_number.dial_translation),
        dial_rule_application=phone_number.dial_rule_application,
        dial_rule_parameter=_stringify(phone_number.dial_rule_parameter),
        dial_rule_description=phone_number.dial_rule_description,
        enable=phone_number.enable,
        notes=phone_number.notes,
        raw_response=phone_number.raw,
    )


def _dial_rule_to_row(
    run: PreflightRun,
    domain_row: PreflightDomain,
    tenant_id: UUID,
    dial_rule: NSDialRule,
) -> PreflightDialRule:
    return PreflightDialRule(
        tenant_id=tenant_id,
        preflight_run_id=run.id,
        preflight_domain_id=domain_row.id,
        source_domain=domain_row.source_domain,
        source_dialrule_id=dial_rule.dialrule,
        dial_plan=dial_rule.dial_plan,
        dial_rule_description=dial_rule.dial_rule_description,
        # Polymorphic user-input fields — stringify at write boundary.
        dial_rule_matching_from_user=_stringify(dial_rule.dial_rule_matching_from_user),
        dial_rule_matching_request_user=_stringify(dial_rule.dial_rule_matching_request_user),
        dial_rule_matching_to_user=_stringify(dial_rule.dial_rule_matching_to_user),
        dial_rule_matching_to_host=dial_rule.dial_rule_matching_to_host,
        dial_rule_matching_to_uri=_stringify(dial_rule.dial_rule_matching_to_uri),
        dial_rule_application=dial_rule.dial_rule_application,
        dial_rule_parameter=_stringify(dial_rule.dial_rule_parameter),
        dial_rule_translation_destination_user=_stringify(
            dial_rule.dial_rule_translation_destination_user
        ),
        dial_rule_translation_destination_host=dial_rule.dial_rule_translation_destination_host,
        dial_rule_translation_source_name=_stringify(dial_rule.dial_rule_translation_source_name),
        dial_rule_translation_source_user=_stringify(dial_rule.dial_rule_translation_source_user),
        dial_rule_translation_source_host=dial_rule.dial_rule_translation_source_host,
        dial_rule_responder=_stringify(dial_rule.dial_rule_responder),
        priority=dial_rule.priority,
        time_frame=dial_rule.time_frame,
        enable=dial_rule.enable,
        raw_response=dial_rule.raw,
    )


# ----- Phase 2-iii row converters -------------------------------------------


def _user_to_row(
    run: PreflightRun,
    domain_row: PreflightDomain,
    tenant_id: UUID,
    user: NSUser,
    *,
    variant: str,
    is_destination_writable: bool,
) -> PreflightUser:
    """Convert a NetSapiens User Pydantic record to a PreflightUser row.

    Polymorphic str|int fields (caller_id_*, voicemail_greeting_index)
    coerced via the module-level ``_stringify`` helper. ``variant`` +
    ``is_destination_writable`` are supplied by ``classify_user`` dispatch.
    """
    return PreflightUser(
        tenant_id=tenant_id,
        preflight_run_id=run.id,
        preflight_domain_id=domain_row.id,
        classify_variant=variant,
        is_destination_writable=is_destination_writable,
        source_domain=domain_row.source_domain,
        source_user_ext=user.user,
        login_username=user.login_username,
        service_code=user.service_code,
        name_first_name=user.name_first_name,
        name_last_name=user.name_last_name,
        user_scope=user.user_scope,
        department=user.department,
        site=user.site,
        language_token=user.language_token,
        time_zone=user.time_zone,
        area_code=user.area_code,
        dial_plan=user.dial_plan,
        dial_policy=user.dial_policy,
        # Polymorphic — stringify
        caller_id_name=_stringify(user.caller_id_name),
        caller_id_number=_stringify(user.caller_id_number),
        caller_id_number_emergency=_stringify(user.caller_id_number_emergency),
        voicemail_greeting_index=_stringify(user.voicemail_greeting_index),
        # E911
        emergency_address_id=user.emergency_address_id,
        emergency_address_source=user.emergency_address_source,
        # Compliance
        recording_configuration=user.recording_configuration,
        call_recordings_hide_from_others_enabled=user.call_recordings_hide_from_others_enabled,
        # Account
        email=user.email,
        voicemail_login_pin=user.voicemail_login_pin,
        mfa=list(user.mfa or []),
        # Voicemail config
        vmail_type=user.vmail_type,
        voicemail_enabled=user.voicemail_enabled,
        voicemail_transcription_enabled=user.voicemail_transcription_enabled,
        voicemail_playback_announce_caller_id=user.voicemail_playback_announce_caller_id,
        voicemail_playback_announce_date_time_received=(
            user.voicemail_playback_announce_date_time_received
        ),
        voicemail_playback_sort_newest_to_oldest=user.voicemail_playback_sort_newest_to_oldest,
        email_send_alert_data_storage_limit_reached_enabled=(
            user.email_send_alert_data_storage_limit_reached_enabled
        ),
        email_send_alert_new_missed_call_enabled=user.email_send_alert_new_missed_call_enabled,
        email_send_alert_new_voicemail_enabled=user.email_send_alert_new_voicemail_enabled,
        email_send_alert_new_voicemail_behavior=user.email_send_alert_new_voicemail_behavior,
        email_send_alert_new_voicemail_cc_list_csv=_stringify(
            user.email_send_alert_new_voicemail_cc_list_csv
        ),
        limits_max_data_storage_kilobytes=user.limits_max_data_storage_kilobytes,
        # Audit
        raw_response=user.raw,
    )


def _answer_rule_to_row(
    run: PreflightRun,
    user_row: PreflightUser,
    tenant_id: UUID,
    rule: NSAnswerRule,
) -> PreflightUserAnswerRule:
    """The 7 nested sub-objects live in raw_response only (heterogeneous shapes)."""
    return PreflightUserAnswerRule(
        tenant_id=tenant_id,
        preflight_run_id=run.id,
        preflight_user_id=user_row.id,
        source_domain=user_row.source_domain,
        source_user_ext=user_row.source_user_ext,
        source_time_frame_name=rule.source_time_frame_name,
        ordinal_priority=rule.ordinal_priority,
        is_active=rule.is_active,
        enabled=rule.enabled,
        raw_response=rule.raw,
    )


def _auto_attendant_to_row(
    run: PreflightRun,
    domain_row: PreflightDomain,
    tenant_id: UUID,
    aa: NSAutoAttendant,
) -> PreflightAutoAttendant:
    return PreflightAutoAttendant(
        tenant_id=tenant_id,
        preflight_run_id=run.id,
        preflight_domain_id=domain_row.id,
        attendant_name=aa.attendant_name,
        source_user_ext=aa.source_user_ext,
        starting_prompt=aa.starting_prompt,
        # captured verbatim; 2-iii.5 capture chain ignores per D1
        # (read_path is a Viirtue red herring — see Section 1 Q4).
        # Discovery continues writing it for Discipline 11 audit fidelity
        # (D8 — captured-but-never-read).
        read_path=aa.read_path,
        timeframes=list(aa.timeframes or []),
        raw_response=aa.raw,
    )


def _build_menu_node_row(
    run: PreflightRun,
    domain_row: PreflightDomain,
    tenant_id: UUID,
    aa_row: PreflightAutoAttendant,
    detail: NSAutoAttendantDetail,
    depth: int,
    parent_node_id: UUID | None,
    parent_option_key: str | None,
) -> PreflightAutoAttendantMenuNode:
    """Build one ``PreflightAutoAttendantMenuNode`` ORM row from a fetched
    Pydantic ``AutoAttendantDetail`` (Phase 2-iii.5 Step 4).

    Pure builder — no DB writes, no logging, no warnings. ``_walk``
    (Step 5) assembles the recursion and persists the rows.

    The audio sub-model is flattened to typed ORM columns; the ``options``
    sparse map is serialized to JSONB. Per S3-L3 banked decision, the
    nested ``AutoAttendantOption`` ``model_dump()`` has no ``exclude=``
    arg — ``_NSModel.raw`` is only populated by the root validator
    (parent ``AutoAttendantDetail``), not by child sub-models, so there's
    no redundant raw payload to strip.

    Discipline 11: ``raw_response`` carries the un-lifted Q2 wire shape
    captured by ``AutoAttendantDetail._capture_raw`` (the
    ``auto-attendant`` container intact + audio + identity siblings).
    """
    audio = detail.audio
    return PreflightAutoAttendantMenuNode(
        tenant_id=tenant_id,
        preflight_run_id=run.id,
        preflight_domain_id=domain_row.id,
        preflight_auto_attendant_id=aa_row.id,
        parent_auto_attendant_menu_node_id=parent_node_id,
        parent_option_key=parent_option_key,
        source_user_ext=detail.user,
        prompt_id=detail.starting_prompt,
        time_frame=detail.time_frame,
        depth=depth,
        flag_3digit_dial=detail.flag_3digit_dial,
        flag_4digit_dial=detail.flag_4digit_dial,
        flag_5digit_dial=detail.flag_5digit_dial,
        flag_no_key_press=detail.flag_no_key_press,
        flag_unassigned_key_press=detail.flag_unassigned_key_press,
        audio_filename=audio.filename,
        audio_duration_seconds=audio.file_duration_seconds,
        audio_size_kilobytes=audio.file_size_kilobytes,
        audio_created_at=audio.created_datetime,
        audio_file_access_url=audio.file_access_url,
        audio_script_text=audio.file_script_text,
        audio_source=audio.file_source,
        tts_voice_id=audio.text_to_speech_voice_id,
        tts_language=audio.text_to_speech_language,
        options={key: opt.model_dump(by_alias=True) for key, opt in detail.options.items()},
        raw_response=detail.raw,
    )


async def _fetch_auto_attendant_tree(
    run: PreflightRun,
    domain_row: PreflightDomain,
    tenant_id: UUID,
    aa_row: PreflightAutoAttendant,
    session: AsyncSession,
    client: NetSapiensClient,
    captured_user_exts: set[str],
    captured_aa_by_user_ext: dict[str, PreflightAutoAttendant],
    captured_node_keys: set[tuple[str, str]],
    warnings: list[dict[str, Any]],
) -> None:
    """Walk the AA menu tree rooted at aa_row, per Section 1 D2 + D11.

    Per-AA atomic: full tree lands or none does. Other AAs and other
    entity captures proceed independently (mid-walk transport failure
    aborts this AA's tree only).

    Cross-AA dedup (Step 7 finding): the
    ``uq_preflight_auto_attendant_menu_node_run_user_prompt`` constraint
    enforces one menu-node row per ``(run, user_ext, prompt_id)``. When
    a ``(user, prompt)`` pair is reachable both as a discovery-list AA
    root AND as a recursion target from another AA, the run-level
    ``captured_node_keys`` set lets the SECOND walk short-circuit (the
    first walk already captured the menu node and its full subtree). On
    HARD STOP rollback the set is NOT updated, so a partially-captured
    tree doesn't leak keys.

    Cycle detection set (``visited``) is per-AA tree scope (LOW #12 —
    reset per starting prompt). Two distinct AAs sharing a child prompt
    no longer get their own DB rows (the cross-AA dedup above wins);
    cycles within one tree are detected via the local set.

    See Section 1 D2 algorithm pseudocode for the full contract +
    stop-semantics contrast table (R2-L7).

    Step 5a scaffolding note: the inner ``_walk`` recursion is fully
    implemented here, but the top-level call + ``_AATreeFetchFailed``
    catch + ``session.add_all`` land in Step 6. This function's body
    currently ends in ``pass`` so the suite stays green while Step 5b
    exercises ``_walk`` directly via tests.
    """
    # Cross-AA dedup short-circuit: if this AA's root (user, prompt)
    # has already been captured by another tree walk in this run,
    # skip the entire walk — the menu node and its full subtree are
    # already persisted under the other AA's view of the same node.
    root_key = (aa_row.source_user_ext, aa_row.starting_prompt)
    if root_key in captured_node_keys:
        return

    # Per-AA visited set + captured rows accumulator
    visited: set[tuple[str, str]] = set()
    captured_rows: list[PreflightAutoAttendantMenuNode] = []

    def _lookup_child_starting_prompt(child_user_ext: str) -> str | None:
        """AQ2 resolution: destination-user → child AA's starting_prompt.
        Returns None when discovery captured no AA for this user ext
        (caller surfaces as AA_MENU_NODE_REFERENCES_UNCAPTURED_USER).
        Per §3.1.4 single-AA-per-user lock.
        """
        child_aa = captured_aa_by_user_ext.get(child_user_ext)
        return child_aa.starting_prompt if child_aa else None

    async def _walk(
        user_ext: str,
        prompt_id: str,
        depth: int,
        parent_node_id: UUID | None,
        parent_option_key: str | None,
    ) -> None:
        # Cycle guard — per-AA tree scope per LOW #12.
        if (user_ext, prompt_id) in visited:
            _emit_warning(
                warnings,
                warning_code="AA_MENU_NODE_CYCLE_DETECTED",
                entity_type="auto_attendant_menu_node",
                entity_id=f"{user_ext}#{prompt_id}",
                message=(
                    f"AA tree walk detected cycle at depth {depth}: "
                    f"(user={user_ext}, prompt={prompt_id}) already visited "
                    f"in this tree. Walk stops at this node; partial tree "
                    f"up to this point persists."
                ),
                raw_response={
                    "source_user_ext": user_ext,
                    "prompt_id": prompt_id,
                    "depth": depth,
                    "aa_root_user_ext": aa_row.source_user_ext,
                    "aa_root_prompt_id": aa_row.starting_prompt,
                },
            )
            return  # SOFT STOP per R2-L7

        # Depth guard — practical safety cap per Section 1 D2.
        if depth >= 10:
            _emit_warning(
                warnings,
                warning_code="AA_MENU_TREE_DEPTH_LIMIT_REACHED",
                entity_type="auto_attendant_menu_node",
                entity_id=f"{user_ext}#{prompt_id}",
                message=(
                    f"AA tree walk hit depth cap (10) at "
                    f"(user={user_ext}, prompt={prompt_id}). Walk stops; "
                    f"partial tree up to this point persists."
                ),
                raw_response={
                    "source_user_ext": user_ext,
                    "prompt_id": prompt_id,
                    "depth": depth,
                    "aa_root_user_ext": aa_row.source_user_ext,
                    "aa_root_prompt_id": aa_row.starting_prompt,
                },
            )
            return  # SOFT STOP per R2-L7

        visited.add((user_ext, prompt_id))

        try:
            detail = await client.get_auto_attendant_detail(
                domain_row.source_domain, user_ext, prompt_id
            )
        except NetSapiensNotFound:
            _emit_warning(
                warnings,
                warning_code="AA_MENU_NODE_NOT_FOUND",
                entity_type="auto_attendant_menu_node",
                entity_id=f"{user_ext}#{prompt_id}",
                message=(
                    f"AA detail fetch returned 404 for "
                    f"(user={user_ext}, prompt={prompt_id}). "
                    f"Node + subtree skipped; siblings + other AAs continue."
                ),
                raw_response={
                    "source_user_ext": user_ext,
                    "prompt_id": prompt_id,
                    "depth": depth,
                },
            )
            return  # SOFT STOP per R2-L7 (404 grouped with cycle/depth)
        except NetSapiensError as exc:
            # Transport / 5xx / timeout → HARD STOP for this AA's tree.
            raise _AATreeFetchFailed(
                f"AA detail fetch failed for ({user_ext}, {prompt_id}): {exc}"
            ) from exc

        # Build the node row (R2-M1: node.id populated at construction
        # via default=uuid4 on the ORM class per §2.2 — see ORM module
        # docstring for rationale).
        node = _build_menu_node_row(
            run=run,
            domain_row=domain_row,
            tenant_id=tenant_id,
            aa_row=aa_row,
            detail=detail,
            depth=depth,
            parent_node_id=parent_node_id,
            parent_option_key=parent_option_key,
        )
        captured_rows.append(node)

        # Iterate options per D11 whitelist + R3-L1 explicit leaf dispatch.
        for option_key, option in detail.options.items():
            # Unconfigured option (live-surfaced 2026-05-27): NetSapiens
            # designer can create option-N blocks with just a description
            # and no routing target set. Skip dispatch (no recursion / leaf
            # checks apply) but surface a MANUAL ACTION warning so the
            # operator configures the option in the destination portal.
            if option.destination_application is None:
                _emit_warning(
                    warnings,
                    warning_code="AA_OPTION_UNCONFIGURED",
                    entity_type="auto_attendant_menu_node",
                    entity_id=f"{user_ext}#{prompt_id}#{option_key}",
                    message=(
                        f"Option {option_key} on AA ({user_ext}, {prompt_id}) "
                        "has no destination-application set — designer "
                        "placeholder, not yet routed. MANUAL ACTION: "
                        "configure routing in the destination portal."
                    ),
                    raw_response={
                        "source_user_ext": user_ext,
                        "prompt_id": prompt_id,
                        "option_key": option_key,
                        "description": option.description,
                    },
                )
                continue
            if option.destination_application in _KNOWN_AUTO_ATTENDANT_RECURSION_TRIGGERS:
                # Recursion path: look up child AA's starting prompt.
                child_prompt_id = _lookup_child_starting_prompt(option.destination_user)
                if child_prompt_id is None:
                    _emit_warning(
                        warnings,
                        warning_code="AA_MENU_NODE_REFERENCES_UNCAPTURED_USER",
                        entity_type="auto_attendant_menu_node",
                        entity_id=f"{user_ext}#{prompt_id}#{option_key}",
                        message=(
                            f"Option {option_key} on AA ({user_ext}, {prompt_id}) "
                            f"routes to AA at user {option.destination_user!r} "
                            f"but discovery captured no AA for that user. "
                            f"Treating as leaf."
                        ),
                        raw_response={
                            "source_user_ext": user_ext,
                            "prompt_id": prompt_id,
                            "option_key": option_key,
                            "destination_application": option.destination_application,
                            "destination_user": option.destination_user,
                        },
                    )
                    continue
                await _walk(
                    user_ext=option.destination_user,
                    prompt_id=child_prompt_id,
                    depth=depth + 1,
                    parent_node_id=node.id,
                    parent_option_key=option_key,
                )
            else:
                # Leaf branch per R3-L1 — 3-case explicit dispatch.
                if option.destination_application == "to-user":
                    if (
                        option.destination_user != "[*]"
                        and option.destination_user not in captured_user_exts
                    ):
                        _emit_warning(
                            warnings,
                            warning_code="AA_MENU_NODE_REFERENCES_UNCAPTURED_USER",
                            entity_type="auto_attendant_menu_node",
                            entity_id=f"{user_ext}#{prompt_id}#{option_key}",
                            message=(
                                f"Option {option_key} on AA ({user_ext}, "
                                f"{prompt_id}) routes to user "
                                f"{option.destination_user!r} not in "
                                f"captured users."
                            ),
                            raw_response={
                                "source_user_ext": user_ext,
                                "prompt_id": prompt_id,
                                "option_key": option_key,
                                "destination_application": option.destination_application,
                                "destination_user": option.destination_user,
                            },
                        )
                elif option.destination_application.startswith("sip:"):
                    # Confirmed-leaf SIP URI; "[*]" sentinel per D9 /
                    # Discipline 21 — no user check.
                    pass
                else:
                    # Unknown destination — D11 fallback: capture
                    # verbatim, surface for operator awareness.
                    _emit_warning(
                        warnings,
                        warning_code="AA_OPTION_UNKNOWN_DESTINATION",
                        entity_type="auto_attendant_menu_node",
                        entity_id=f"{user_ext}#{prompt_id}#{option_key}",
                        message=(
                            f"Option {option_key} on AA ({user_ext}, "
                            f"{prompt_id}) has unknown "
                            f"destination-application "
                            f"{option.destination_application!r}. "
                            f"Treated as leaf; raw value captured for "
                            f"operator review."
                        ),
                        raw_response={
                            "source_user_ext": user_ext,
                            "prompt_id": prompt_id,
                            "option_key": option_key,
                            "destination_application": option.destination_application,
                            "destination_user": option.destination_user,
                        },
                        severity="info",  # R2-L3 rationale
                    )

    # HIGH #4 per-AA atomicity: transport/5xx/timeout mid-walk → SKIP
    # session.add_all (partial tree is rolled back for THIS AA only).
    # Soft-stop paths (cycle / depth / 404) are absorbed inside _walk
    # without raising and DO persist the partial tree they built (R2-L7
    # contrast). The preflight_auto_attendant discovery row stays in
    # both cases — Phase 2-iii is unaffected.
    try:
        await _walk(
            user_ext=aa_row.source_user_ext,
            prompt_id=aa_row.starting_prompt,
            depth=0,
            parent_node_id=None,
            parent_option_key=None,
        )
    except _AATreeFetchFailed as exc:
        _emit_warning(
            warnings,
            warning_code="AA_MENU_TREE_FETCH_FAILED",
            entity_type="auto_attendant",
            entity_id=aa_row.source_user_ext,
            message=(
                f"Tree walk for AA (user={aa_row.source_user_ext}, "
                f"prompt={aa_row.starting_prompt}) aborted due to "
                f"transport / 5xx / timeout failure. Partial tree NOT "
                f"persisted (per-AA atomicity). Other AAs + entity "
                f"captures continue. Error: {exc}"
            ),
            raw_response={
                "source_user_ext": aa_row.source_user_ext,
                "starting_prompt": aa_row.starting_prompt,
                "error": str(exc),
            },
        )
        return  # Skip session.add_all — full rollback for this AA's tree.

    # Full tree fetched (with or without soft-stop subtree pruning) —
    # bulk-add as a single op. Empty captured_rows (root cycle on a
    # pre-visited prompt — practically impossible at depth=0 since
    # visited starts empty) is a no-op.
    if captured_rows:
        session.add_all(captured_rows)
        # Cross-AA dedup bookkeeping: only mark keys as captured AFTER
        # the successful add_all. On HARD STOP rollback (catch above)
        # captured_rows is discarded and these keys never enter the
        # run-level set, so a future walk can retry.
        for row in captured_rows:
            captured_node_keys.add((row.source_user_ext, row.prompt_id))


def _call_queue_to_row(
    run: PreflightRun,
    domain_row: PreflightDomain,
    tenant_id: UUID,
    list_record: NSCallQueue,
    detail_record: NSCallQueue,
) -> PreflightCallQueue:
    """Merge list-endpoint runtime aggregates with detail-endpoint
    compliance config (``recording-configuration``).

    Merge semantics per HANDOFF.md "Multi-endpoint merge into one row":
      - str-typed fields: detail overlays list via falsy-or-fallback
        (``detail.field or list.field``). Empty string in detail falls
        through to list.
      - int-typed fields: detail overlays list via ``is not None``
        (preserves ``0`` as a valid value).
      - detail-only fields (recording_configuration): sourced from detail.
      - list-only fields (agent_loggedin_count, etc.): sourced from list.
      - raw_response: carries both endpoints' raw bags for full audit.

    Untested on actually-divergent data — first real divergence between
    detail and list endpoints will surface as a live-verification finding.
    """
    # str-fields use falsy-or
    description = detail_record.description or list_record.description
    callqueue_dispatch_type = (
        detail_record.callqueue_dispatch_type or list_record.callqueue_dispatch_type
    )
    callqueue_calculate_statistics = (
        detail_record.callqueue_calculate_statistics or list_record.callqueue_calculate_statistics
    )
    callqueue_agent_auto_logout_after_missed = (
        detail_record.callqueue_agent_auto_logout_after_missed
        or list_record.callqueue_agent_auto_logout_after_missed
    )
    callqueue_debug = detail_record.callqueue_debug or list_record.callqueue_debug
    callqueue_force_full_intro_playback = (
        detail_record.callqueue_force_full_intro_playback
        or list_record.callqueue_force_full_intro_playback
    )
    callqueue_require_available_agents_to_accept_new_callers = (
        detail_record.callqueue_require_available_agents_to_accept_new_callers
        or list_record.callqueue_require_available_agents_to_accept_new_callers
    )
    callqueue_sms_enable = detail_record.callqueue_sms_enable or list_record.callqueue_sms_enable
    site = detail_record.site or list_record.site
    subscriber_group = detail_record.subscriber_group or list_record.subscriber_group

    # int-fields use `is not None` to preserve 0
    def _intmerge(d: int | None, lst: int | None) -> int | None:
        return d if d is not None else lst

    return PreflightCallQueue(
        tenant_id=tenant_id,
        preflight_run_id=run.id,
        preflight_domain_id=domain_row.id,
        source_domain=domain_row.source_domain,
        source_callqueue_ext=list_record.callqueue,
        description=description,
        callqueue_dispatch_type=callqueue_dispatch_type,
        callqueue_calculate_statistics=callqueue_calculate_statistics,
        callqueue_agent_auto_logout_after_missed=callqueue_agent_auto_logout_after_missed,
        callqueue_agent_dispatch_timeout_seconds=_intmerge(
            detail_record.callqueue_agent_dispatch_timeout_seconds,
            list_record.callqueue_agent_dispatch_timeout_seconds,
        ),
        callqueue_debug=callqueue_debug,
        callqueue_force_full_intro_playback=callqueue_force_full_intro_playback,
        callqueue_max_callback_queueing_hours=_intmerge(
            detail_record.callqueue_max_callback_queueing_hours,
            list_record.callqueue_max_callback_queueing_hours,
        ),
        callqueue_max_current_callers_to_accept_new_callers=_intmerge(
            detail_record.callqueue_max_current_callers_to_accept_new_callers,
            list_record.callqueue_max_current_callers_to_accept_new_callers,
        ),
        callqueue_max_current_wait_to_accept_new_callers_seconds=_intmerge(
            detail_record.callqueue_max_current_wait_to_accept_new_callers_seconds,
            list_record.callqueue_max_current_wait_to_accept_new_callers_seconds,
        ),
        callqueue_max_wait_timeout_minutes=_intmerge(
            detail_record.callqueue_max_wait_timeout_minutes,
            list_record.callqueue_max_wait_timeout_minutes,
        ),
        callqueue_require_available_agents_to_accept_new_callers=(
            callqueue_require_available_agents_to_accept_new_callers
        ),
        callqueue_sms_enable=callqueue_sms_enable,
        site=site,
        subscriber_group=subscriber_group,
        # Compliance (detail only)
        recording_configuration=detail_record.recording_configuration,
        # Queue-only (NULL on parks)
        callqueue_count_agents_total=_intmerge(
            detail_record.callqueue_count_agents_total,
            list_record.callqueue_count_agents_total,
        ),
        callqueue_sim_ring_1st_round=list_record.callqueue_sim_ring_1st_round,
        callqueue_sim_ring_increment=list_record.callqueue_sim_ring_increment,
        # List-only runtime aggregates
        agent_loggedin_count=list_record.agent_loggedin_count,
        callqueue_count_agents_available=list_record.callqueue_count_agents_available,
        active_queued_calls_total_current=list_record.active_queued_calls_total_current,
        # Unknown-shape field
        callqueue_source_match=(
            detail_record.callqueue_source_match
            if detail_record.callqueue_source_match is not None
            else list_record.callqueue_source_match
        ),
        # Audit (both endpoints' raw bags)
        raw_response={
            "list_endpoint": list_record.raw,
            "detail_endpoint": detail_record.raw,
        },
    )


def _agent_to_row(
    run: PreflightRun,
    tenant_id: UUID,
    agent: NSCallQueueAgent,
) -> PreflightCallQueueAgent:
    return PreflightCallQueueAgent(
        tenant_id=tenant_id,
        preflight_run_id=run.id,
        source_domain=agent.domain,
        source_callqueue_ext=agent.callqueue,
        callqueue_agent_id=agent.callqueue_agent_id,
        login_username=agent.login_username,
        name_first_name=agent.name_first_name,
        name_last_name=agent.name_last_name,
        name_full_name=agent.name_full_name,
        ordinal_order=agent.ordinal_order,
        callqueue_agent_availability_type=agent.callqueue_agent_availability_type,
        callqueue_agent_availability_for_dispatch=agent.callqueue_agent_availability_for_dispatch,
        callqueue_agent_wrap_up_allowance_seconds=agent.callqueue_agent_wrap_up_allowance_seconds,
        callqueue_agent_has_registered_devices=agent.callqueue_agent_has_registered_devices,
        callqueue_agent_dispatch_queue_priority_ordinal=(
            agent.callqueue_agent_dispatch_queue_priority_ordinal
        ),
        auto_ans=agent.auto_ans,
        # Polymorphic: int (single queue) or "2000,2001" (multi-queue).
        queue_list=_stringify(agent.queue_list),
        queue_list_status=agent.queue_list_status,
        raw_response=agent.raw,
    )


# ----- Phase 2-iv row converters --------------------------------------------


async def _phone_to_row(
    run: PreflightRun,
    domain_row: PreflightDomain,
    tenant_id: UUID,
    phone: NSPhone,
) -> PreflightPhone:
    """Convert a NetSapiens Phone Pydantic record to a PreflightPhone row.

    Encrypts ``device_provisioning_password`` under a per-row DEK
    (Discipline 13). Empty / whitespace-only password → ``_present=False``
    and no DEK consumption (A6 + Discipline 18 invariant). On encryption,
    the source field in ``raw_response`` is replaced with the
    ``"[ENCRYPTED]"`` sentinel (Discipline 12).

    All 24 SIP URI slots enumerated explicitly per C1.
    """
    pp_plain = phone.device_provisioning_password
    pp_present = bool(pp_plain and pp_plain.strip())  # A6

    plaintexts: dict[str, bytes | None] = {}
    if pp_present:
        plaintexts["device_provisioning_password"] = pp_plain.encode("utf-8")
    encrypted_dek, envelopes = await encrypt_row_fields(plaintexts)

    raw = dict(phone.model_dump(by_alias=True, exclude_none=False))
    if pp_present:
        raw["device-provisioning-password"] = "[ENCRYPTED]"

    pp_env = envelopes.get("device_provisioning_password")

    return PreflightPhone(
        tenant_id=tenant_id,
        preflight_run_id=run.id,
        preflight_domain_id=domain_row.id,
        source_domain=domain_row.source_domain,
        device_provisioning_mac_address=phone.device_provisioning_mac_address,
        device_provisioning_username=phone.device_provisioning_username,
        device_provisioning_registration_core_server=(
            phone.device_provisioning_registration_core_server
        ),
        device_provisioning_sip_transport_protocol=(
            phone.device_provisioning_sip_transport_protocol
        ),
        device_models_brand_and_model=phone.device_models_brand_and_model,
        # 24 SIP URI slots enumerated explicitly (C1 — no loops).
        device_provisioning_sip_uri_1=phone.device_provisioning_sip_uri_1,
        device_provisioning_sip_uri_2=phone.device_provisioning_sip_uri_2,
        device_provisioning_sip_uri_3=phone.device_provisioning_sip_uri_3,
        device_provisioning_sip_uri_4=phone.device_provisioning_sip_uri_4,
        device_provisioning_sip_uri_5=phone.device_provisioning_sip_uri_5,
        device_provisioning_sip_uri_6=phone.device_provisioning_sip_uri_6,
        device_provisioning_sip_uri_7=phone.device_provisioning_sip_uri_7,
        device_provisioning_sip_uri_8=phone.device_provisioning_sip_uri_8,
        device_provisioning_sip_uri_9=phone.device_provisioning_sip_uri_9,
        device_provisioning_sip_uri_10=phone.device_provisioning_sip_uri_10,
        device_provisioning_sip_uri_11=phone.device_provisioning_sip_uri_11,
        device_provisioning_sip_uri_12=phone.device_provisioning_sip_uri_12,
        device_provisioning_sip_uri_13=phone.device_provisioning_sip_uri_13,
        device_provisioning_sip_uri_14=phone.device_provisioning_sip_uri_14,
        device_provisioning_sip_uri_15=phone.device_provisioning_sip_uri_15,
        device_provisioning_sip_uri_16=phone.device_provisioning_sip_uri_16,
        device_provisioning_sip_uri_17=phone.device_provisioning_sip_uri_17,
        device_provisioning_sip_uri_18=phone.device_provisioning_sip_uri_18,
        device_provisioning_sip_uri_19=phone.device_provisioning_sip_uri_19,
        device_provisioning_sip_uri_20=phone.device_provisioning_sip_uri_20,
        device_provisioning_sip_uri_21=phone.device_provisioning_sip_uri_21,
        device_provisioning_sip_uri_22=phone.device_provisioning_sip_uri_22,
        device_provisioning_sip_uri_23=phone.device_provisioning_sip_uri_23,
        device_provisioning_sip_uri_24=phone.device_provisioning_sip_uri_24,
        device_models_overrides_blob=phone.device_models_overrides_blob,
        device_sip_registration_state=phone.device_sip_registration_state,
        device_sip_registration_expires_datetime=(phone.device_sip_registration_expires_datetime),
        device_provisioning_last_retrieved_datetime=(
            phone.device_provisioning_last_retrieved_datetime
        ),
        dir_inc=phone.dir_inc,
        notes=phone.notes,
        global_one_time_pass=phone.global_one_time_pass,
        reseller=phone.reseller,
        # Encryption envelope. Discipline 18: encrypted_dek non-None iff
        # at least one *_present=True (envelopes is non-empty in that case).
        encrypted_dek=encrypted_dek if envelopes else None,
        device_provisioning_password_encrypted=pp_env.encrypted if pp_env else None,
        device_provisioning_password_iv=pp_env.iv if pp_env else None,
        device_provisioning_password_auth_tag=pp_env.auth_tag if pp_env else None,
        device_provisioning_password_present=pp_present,
        raw_response=raw,
    )


async def _user_device_to_row(
    run: PreflightRun,
    user_row: PreflightUser,
    tenant_id: UUID,
    d: NSUserDevice,
    *,
    variant: str,
    is_destination_writable: bool,
) -> PreflightUserDevice:
    """Convert a NetSapiens UserDevice Pydantic record to a row.

    Encrypts BOTH password fields under a SHARED per-row DEK (Discipline
    13). Each field's ``_present`` flag derived per A6 (truthy + stripped
    non-empty). Source fields redacted in ``raw_response`` when present
    (Discipline 12).

    ``classify_endpoint_type`` and ``is_destination_writable`` are
    supplied by the caller — the dispatcher runs in the caller's scope
    so the same classify result can drive both the row value and the
    alignment-warning evaluation.

    Polymorphic ``caller_id_number_emergency`` (str | int | None) is
    coerced via ``_stringify`` (Phase 2-ii discipline).
    """
    pp_plain = d.device_provisioning_password
    srp_plain = d.device_sip_registration_password
    pp_present = bool(pp_plain and pp_plain.strip())
    srp_present = bool(srp_plain and srp_plain.strip())

    plaintexts: dict[str, bytes | None] = {}
    if pp_present:
        plaintexts["device_provisioning_password"] = pp_plain.encode("utf-8")
    if srp_present:
        plaintexts["device_sip_registration_password"] = srp_plain.encode("utf-8")
    encrypted_dek, envelopes = await encrypt_row_fields(plaintexts)

    raw = dict(d.model_dump(by_alias=True, exclude_none=False))
    if pp_present:
        raw["device-provisioning-password"] = "[ENCRYPTED]"
    if srp_present:
        raw["device-sip-registration-password"] = "[ENCRYPTED]"

    pp_env = envelopes.get("device_provisioning_password")
    srp_env = envelopes.get("device_sip_registration_password")

    return PreflightUserDevice(
        tenant_id=tenant_id,
        preflight_run_id=run.id,
        preflight_domain_id=user_row.preflight_domain_id,
        preflight_user_id=user_row.id,
        source_domain=user_row.source_domain,
        source_user_ext=user_row.source_user_ext,
        device=d.device,
        login_username=d.login_username,
        name_full_name=d.name_full_name,
        classify_endpoint_type=variant,
        is_destination_writable=is_destination_writable,
        device_provisioning_mac_address=d.device_provisioning_mac_address,
        device_sip_registration_user_agent=d.device_sip_registration_user_agent,
        device_sip_registration_state=d.device_sip_registration_state,
        device_sip_registration_uri=d.device_sip_registration_uri,
        emergency_address_id=d.emergency_address_id,
        caller_id_number_emergency=_stringify(d.caller_id_number_emergency),
        device_provisioning_line=d.device_provisioning_line,
        device_provisioning_username=d.device_provisioning_username,
        device_provisioning_registration_core_server=(
            d.device_provisioning_registration_core_server
        ),
        device_provisioning_sip_transport_protocol=(d.device_provisioning_sip_transport_protocol),
        device_provisioning_overrides=d.device_provisioning_overrides,
        device_models_model=d.device_models_model,
        device_level_call_recording_enabled=d.device_level_call_recording_enabled,
        device_srtp_enabled=d.device_srtp_enabled,
        device_push_enabled=d.device_push_enabled,
        device_force_notify_new_voicemails_enabled=(d.device_force_notify_new_voicemails_enabled),
        auto_answer_enabled=d.auto_answer_enabled,
        core_server=d.core_server,
        emergency_address_source_ip_address=d.emergency_address_source_ip_address,
        # Encryption envelope — one shared encrypted_dek across both fields
        # (Discipline 13). Discipline 18 invariant holds by construction.
        encrypted_dek=encrypted_dek if envelopes else None,
        device_provisioning_password_encrypted=pp_env.encrypted if pp_env else None,
        device_provisioning_password_iv=pp_env.iv if pp_env else None,
        device_provisioning_password_auth_tag=pp_env.auth_tag if pp_env else None,
        device_provisioning_password_present=pp_present,
        device_sip_registration_password_encrypted=(srp_env.encrypted if srp_env else None),
        device_sip_registration_password_iv=srp_env.iv if srp_env else None,
        device_sip_registration_password_auth_tag=(srp_env.auth_tag if srp_env else None),
        device_sip_registration_password_present=srp_present,
        raw_response=raw,
    )


# ----- Phase 2-iv.2: address reference derivation ---------------------------


def _make_ref(
    run: PreflightRun,
    tenant_id: UUID,
    domain_row: PreflightDomain,
    addr: PreflightAddress,
    *,
    reference_scope: str,
    referencing_entity_type: str,
    source_user_ext: str | None,
    source_device_id: str | None,
) -> PreflightAddressReference:
    """Construct a PreflightAddressReference row for the derivation pass.

    Module-level helper (not inner closure) per Section 3 §3.3 lock —
    5 call sites (4 scope variants + orphan path), small readability
    win over inline kwarg construction. Accepts the parent run /
    tenant / domain / address context once each rather than threading
    them through every emit site.
    """
    return PreflightAddressReference(
        tenant_id=tenant_id,
        preflight_run_id=run.id,
        preflight_domain_id=domain_row.id,
        preflight_address_id=addr.id,
        source_emergency_address_id=addr.source_emergency_address_id,
        reference_scope=reference_scope,
        referencing_entity_type=referencing_entity_type,
        source_user_ext=source_user_ext,
        source_device_id=source_device_id,
    )


async def _derive_address_references(
    *,
    run: PreflightRun,
    tenant_id: UUID,
    domain_row: PreflightDomain,
    session: AsyncSession,
    captured_addresses: list[PreflightAddress],
    captured_users: list[PreflightUser],
    captured_user_devices: list[PreflightUserDevice],
    warnings: list[dict[str, Any]],
) -> None:
    """Derive preflight_address_reference rows from captured addresses
    + users + user_devices.

    Per Section 1 §1.4 algorithm. Accumulates reference rows in memory,
    calls session.add_all() once at the end. Emits 2 warnings
    (ADDRESS_REFERENCED_BUT_UNCAPTURED, DUPLICATE_ADDRESS_RECORDED)
    into the supplied warnings list.

    All captured collections are passed in to avoid a second SQL
    round-trip — they're already in scope from start_run's accumulator
    pattern.

    Empty captured_addresses behavior: produces zero reference rows
    AND fires one ADDRESS_REFERENCED_BUT_UNCAPTURED warning per
    non-empty emergency_address_id on any captured user/user_device.
    Correct behavior — surfaces the gap loudly. Does not raise.
    """
    # Build resolution index: source_emergency_address_id → preflight_address row.
    # On duplicates (per D7), keep the row with the lowest id UUID — deterministic
    # tie-break. Track duplicates for the DUPLICATE_ADDRESS_RECORDED warning.
    address_by_source_id: dict[str, PreflightAddress] = {}
    duplicate_source_ids: set[str] = set()
    for addr in captured_addresses:
        src_id = addr.source_emergency_address_id
        if src_id in address_by_source_id:
            duplicate_source_ids.add(src_id)
            if addr.id < address_by_source_id[src_id].id:
                address_by_source_id[src_id] = addr
        else:
            address_by_source_id[src_id] = addr

    new_refs: list[PreflightAddressReference] = []
    # Tuple shape mirrors uq_preflight_address_reference_run_id_scope_user_device
    # unique index (per §2.3 / §2.4). Keep in sync if either changes.
    emitted_keys: set[tuple[str, str, str | None, str | None]] = set()
    referenced_address_ids: set[UUID] = set()

    def _try_emit(ref: PreflightAddressReference) -> bool:
        """Skip if (source_id, scope, user_ext, device_id) already emitted.
        Mirrors the DB unique index shape exactly. Returns True if appended,
        False if skipped — return value preserved for tests that may want
        to assert success-vs-skip behavior at boundary cases.

        Inner closure per Section 3 §3.3 lock: captures new_refs,
        emitted_keys, referenced_address_ids from the enclosing scope.
        Not exported — keeps dedup-tracking state private to the
        derivation pass.
        """
        key = (
            ref.source_emergency_address_id,
            ref.reference_scope,
            ref.source_user_ext,
            ref.source_device_id,
        )
        if key in emitted_keys:
            return False
        emitted_keys.add(key)
        new_refs.append(ref)
        referenced_address_ids.add(ref.preflight_address_id)
        return True

    # Step 1: per-address scope detection (caller_id + domain only here).
    # Deferred addresses (user-ext interpretation) are resolved in Steps 2-3
    # (user-scope / device-scope) or Step 4 (orphan if no referencer).
    # Multi-role addresses (per D5) accumulate multiple reference rows
    # across steps.
    for addr in captured_addresses:
        if addr.source_user_id == "address_endpoint":
            _try_emit(
                _make_ref(
                    run,
                    tenant_id,
                    domain_row,
                    addr,
                    reference_scope="caller_id",
                    referencing_entity_type="caller_id_endpoint",
                    source_user_ext=None,
                    source_device_id=None,
                )
            )
        # Per Section 1 D10: source_user_id == "*" is the canonical
        # domain-default sentinel returned by NetSapiens. The
        # is_domain_default boolean is an unreliable secondary signal
        # — live Viirtue data (Step 10 run 915c56d3) ships
        # is_domain_default=False on the domain-default address even
        # when user="*" identifies it as such.
        elif addr.source_user_id == "*":
            _try_emit(
                _make_ref(
                    run,
                    tenant_id,
                    domain_row,
                    addr,
                    reference_scope="domain",
                    referencing_entity_type="domain",
                    source_user_ext=None,
                    source_device_id=None,
                )
            )

    # Step 2: per-user references (filters empty per D6).
    for user in captured_users:
        eid = (user.emergency_address_id or "").strip()
        if not eid:
            continue
        addr = address_by_source_id.get(eid)
        if addr is None:
            _emit_warning(
                warnings,
                warning_code="ADDRESS_REFERENCED_BUT_UNCAPTURED",
                entity_type="user",
                entity_id=user.source_user_ext,
                message=(
                    f"User {user.source_user_ext} references "
                    f"emergency-address-id {user.emergency_address_id!r} "
                    f"not in captured /addresses for this domain"
                ),
                raw_response={
                    "source_user_ext": user.source_user_ext,
                    "emergency_address_id": user.emergency_address_id,
                },
            )
            continue
        _try_emit(
            _make_ref(
                run,
                tenant_id,
                domain_row,
                addr,
                reference_scope="user",
                referencing_entity_type="user",
                source_user_ext=user.source_user_ext,
                source_device_id=None,
            )
        )

    # Step 3: per-device references (filters empty per D6).
    for device in captured_user_devices:
        eid = (device.emergency_address_id or "").strip()
        if not eid:
            continue
        addr = address_by_source_id.get(eid)
        if addr is None:
            _emit_warning(
                warnings,
                warning_code="ADDRESS_REFERENCED_BUT_UNCAPTURED",
                entity_type="user_device",
                entity_id=f"{device.source_user_ext}#{device.device}",
                message=(
                    f"Device {device.device} on user {device.source_user_ext} "
                    f"references emergency-address-id "
                    f"{device.emergency_address_id!r} "
                    f"not in captured /addresses for this domain"
                ),
                raw_response={
                    "source_user_ext": device.source_user_ext,
                    "source_device_id": device.device,
                    "emergency_address_id": device.emergency_address_id,
                },
            )
            continue
        _try_emit(
            _make_ref(
                run,
                tenant_id,
                domain_row,
                addr,
                reference_scope="device",
                referencing_entity_type="user_device",
                source_user_ext=device.source_user_ext,
                source_device_id=device.device,
            )
        )

    # Step 4: orphans (address rows with no reference after steps 1-3).
    for addr in captured_addresses:
        if addr.id in referenced_address_ids:
            continue
        _try_emit(
            _make_ref(
                run,
                tenant_id,
                domain_row,
                addr,
                reference_scope="orphan",
                referencing_entity_type="none",
                source_user_ext=None,
                source_device_id=None,
            )
        )

    # Bulk-add all reference rows; session-flush at end of start_run
    # handles persistence.
    session.add_all(new_refs)

    # Step 6: DUPLICATE_ADDRESS_RECORDED (one warning per duplicate source_id).
    # Uses severity="info" per Section 1 D9 + Section 3 §3.4 — non-error-class
    # signal for operator awareness, doesn't fail the run.
    for dup_id in sorted(duplicate_source_ids):
        matching_addr_ids = [
            str(a.id) for a in captured_addresses if a.source_emergency_address_id == dup_id
        ]
        _emit_warning(
            warnings,
            warning_code="DUPLICATE_ADDRESS_RECORDED",
            entity_type="address",
            entity_id=dup_id,
            message=(
                f"Multiple preflight_address rows captured for source "
                f"emergency-address-id {dup_id!r} within run {run.id}; "
                f"reference rows FK'd to the lowest-id row. "
                f"All matching ids: {matching_addr_ids}"
            ),
            raw_response={
                "source_emergency_address_id": dup_id,
                "matching_preflight_address_ids": matching_addr_ids,
            },
            severity="info",
        )


async def create_pending_run(
    session: AsyncSession,
    *,
    mapping_id: UUID,
) -> PreflightRun:
    """Validate mapping and create a pending PreflightRun row.

    Used by the POST endpoint (Phase 2-v Step 7) to create the run row
    before enqueueing the Celery task.  The caller is responsible for
    committing and then enqueuing ``start_preflight_task``.

    Raises:
        PreflightMappingNotFound: mapping doesn't exist in this tenant.
        PreflightMappingMisconfigured: mapping has no source_credential_id.
    """
    tenant_id = current_tenant_id_var.get()
    if tenant_id is None:
        raise RuntimeError("create_pending_run called without tenant context")
    mapping = await _load_mapping(session, mapping_id)
    if mapping is None:
        raise PreflightMappingNotFound(f"Mapping {mapping_id} not found")
    if mapping.source_credential_id is None:
        raise PreflightMappingMisconfigured(
            "This mapping has no source credential set. Configure a source "
            "credential on the mapping before running preflight."
        )
    run = PreflightRun(
        tenant_id=tenant_id,
        mapping_id=mapping.id,
        status="pending",
        warnings=[],
    )
    session.add(run)
    await session.flush()
    return run


async def start_run(
    session: AsyncSession,
    redis: redis_async.Redis,
    *,
    mapping_id: UUID,
    run: PreflightRun | None = None,
) -> PreflightRun:
    """Synchronously execute a preflight capture for one mapping.

    Returns the completed (or failed) PreflightRun row. Raises:
      - ``PreflightMappingNotFound`` if mapping doesn't exist in tenant.
      - ``PreflightMappingMisconfigured`` if mapping has no source credential.
      - ``NetSapiensError`` (subtype) if the source platform call failed —
        the run is marked status='failed' and error_message is persisted
        before re-raising so the route returns the right HTTP status.
    """
    tenant_id = current_tenant_id_var.get()
    if tenant_id is None:
        raise RuntimeError("start_run called without tenant context")

    mapping = await _load_mapping(session, mapping_id)
    if mapping is None:
        raise PreflightMappingNotFound(f"Mapping {mapping_id} not found")
    if mapping.source_credential_id is None:
        raise PreflightMappingMisconfigured(
            "This mapping has no source credential set. Configure a source "
            "credential on the mapping before running preflight."
        )

    if run is None:
        run = PreflightRun(
            tenant_id=tenant_id,
            mapping_id=mapping.id,
            status="running",
            warnings=[],
        )
        session.add(run)
        await session.flush()

    try:
        client = await NetSapiensClient.from_credential(
            mapping.source_credential_id, session, redis
        )
        ns_domain = await client.get_domain(mapping.source_domain)
        domain_row = _domain_to_row(run, tenant_id, ns_domain)
        session.add(domain_row)
        await session.flush()

        # Phase 2-iv.2 §3.1 + §2.1 — capture chain calls the
        # ?show_all_personal=yes variant so user-scope + device-scope
        # + caller_id_endpoint records surface in addition to the
        # bare domain default.
        addresses = await client.list_addresses_all_personal(mapping.source_domain)

        # Alignment check (Phase 2 capture discipline): when the parent
        # domain points at an emergency_address_id but list_addresses comes
        # back empty, something is misaligned — usually a missing query
        # param or an envelope-shape mismatch on the source platform. Don't
        # fail the run (the address list is informational, not required to
        # succeed), but log a structured warning so the smoke-test eye
        # catches it. Pattern repeats for phone-numbers → addresses,
        # users → phones/devices in Phase 2-ii/iii/iv.
        if not addresses and ns_domain.emergency_address_id:
            log.warning(
                "preflight_alignment_mismatch",
                extra={
                    "source_domain": mapping.source_domain,
                    "expected_emergency_address_id": ns_domain.emergency_address_id,
                    "captured_address_count": 0,
                    "preflight_run_id": str(run.id),
                },
            )

        # Phase 2-iv.2: accumulate address row objects in-memory for
        # the post-capture _derive_address_references pass. Avoids a
        # second SQL round-trip in derivation.
        captured_address_rows: list[PreflightAddress] = []
        for addr in addresses:
            address_row = _address_to_row(run, domain_row, tenant_id, addr)
            session.add(address_row)
            captured_address_rows.append(address_row)

        # Phase 2-iv.2: explicit flush so preflight_address.id is populated
        # before _derive_address_references runs at end of start_run.
        # Without this, derivation relies on SQLAlchemy auto-flush
        # ordering — fragile. Matches the line-1210 precedent:
        # "populate row.id for child FK".
        await session.flush()

        # ----- Phase 2-ii.5: time frames (discriminated union) --------------
        # The list endpoint returns the full nested shape for both
        # ``always`` (no nested data) and ``days-of-week`` (nested
        # ``timeframe-days-of-week-array``). Phase 2-ii's N+1 detail
        # fetch was dropped — real list responses are self-sufficient
        # and the detail endpoint doesn't carry the ``timeframe-type``
        # discriminator anyway. See HANDOFF.md "N+1 detail-fetch
        # reversal" and "Entity-type discriminators."
        time_frames = await client.list_time_frames(mapping.source_domain)
        for tf in time_frames:
            tf_row = _time_frame_to_row(run, domain_row, tenant_id, tf)
            session.add(tf_row)
            await session.flush()  # populate tf_row.id for child FK
            if isinstance(tf, NSTimeFrameDaysOfWeek):
                for entry in tf.timeframe_days_of_week_array:
                    session.add(_days_of_week_entry_to_row(run, tf_row, tenant_id, entry))
            elif isinstance(tf, NSTimeFrameSpecificDates):
                # Live-surfaced on fontainmechanical.com.mv 2026-05-26.
                # Capture stores the parent row + the full payload in
                # raw_response; the migration writer doesn't yet know
                # the specific-dates field shape, so it creates an
                # empty shell. Flag for manual destination config.
                warnings = list(run.warnings or [])
                warnings.append(
                    {
                        "warning_code": "TIMEFRAME_SPECIFIC_DATES_NOT_FULLY_MIGRATED",
                        "severity": "manual_action",
                        "entity_type": "time_frame",
                        "entity_id": tf.timeframe_name,
                        "message": (
                            f"time_frame {tf.timeframe_name!r} has "
                            "timeframe-type='specific-dates' — captured "
                            "losslessly into raw_response, but the "
                            "migration writer creates an empty shell. "
                            "MANUAL ACTION: configure the specific-dates "
                            "schedule by hand in the destination portal."
                        ),
                        "raw_response": None,
                    }
                )
                run.warnings = warnings
            # NSTimeFrameAlways: no child rows; parent row alone is correct.

        # ----- Phase 2-ii: phone numbers ------------------------------------
        phone_numbers = await client.list_phone_numbers(mapping.source_domain)
        captured_phonenumbers: set[str] = {pn.phonenumber for pn in phone_numbers}
        for pn in phone_numbers:
            session.add(_phone_number_to_row(run, domain_row, tenant_id, pn))

        # ----- Phase 2-ii: dial rules + alignment warning -------------------
        # NOTE (Phase 2-iii): warning shape rotated from ``{"kind": ...}``
        # to the locked Phase 2-iii shape (warning_code/severity/
        # entity_type/entity_id/message/raw_response). BREAKING change
        # to PreflightRunDetail.warnings JSON shape, declared in commit
        # message. No external consumers (frontend Phase 2-vi not shipped).
        dial_rules = await client.list_dial_rules(mapping.source_domain)
        warnings: list[dict[str, Any]] = list(run.warnings or [])
        # Live-surfaced on 123medicaltransport.com 2026-05-27: NetSapiens
        # can return two+ distinct dial rules with the same ``dialrule``
        # base64-id (e.g., timeframe-toggle pairs that share a key). The
        # DB enforces unique on (preflight_run_id, source_dialrule_id),
        # so an unmodified second insert 23505s.
        #
        # 2026-06-17: changed from drop-with-warning to
        # PRESERVE-WITH-SYNTHETIC-SUFFIX (operator-flagged on
        # 123medicaltransport rerun: dropping the duplicates lost real
        # routing behavior). The duplicate's ``source_dialrule_id`` is
        # suffixed with ``#dup{N}`` so the DB unique constraint passes
        # and every variant migrates downstream. The migration writer
        # keys destination match on ``dial-rule-matching-to-uri`` (not
        # the synthetic source id), so the suffix is purely a capture-
        # side disambiguator. An INFO warning still surfaces each
        # collision so operators can audit the rules in the destination.
        seen_dialrule_ids: set[str] = set()
        dup_counter: dict[str, int] = {}
        for dr in dial_rules:
            base_id = dr.dialrule
            if base_id in seen_dialrule_ids:
                idx = dup_counter.get(base_id, 1) + 1
                dup_counter[base_id] = idx
                synthetic_id = f"{base_id}#dup{idx}"
                _emit_warning(
                    warnings,
                    warning_code="DUPLICATE_DIAL_RULE_RECORDED",
                    entity_type="dial_rule",
                    entity_id=synthetic_id,
                    message=(
                        f"Source returned multiple dial rules sharing id "
                        f"{base_id!r} (commonly a timeframe-toggle pair). "
                        f"Captured this variant as {synthetic_id!r} so all "
                        f"routing behavior is preserved; the migration "
                        f"writer keys on ``dial-rule-matching-to-uri`` so "
                        f"the suffix is invisible to the destination. "
                        f"MANUAL ACTION: verify all variants are present in "
                        f"the destination portal after migration."
                    ),
                    raw_response={
                        "original_dial_rule_id": base_id,
                        "synthetic_dial_rule_id": synthetic_id,
                        "description": dr.dial_rule_description,
                        "application": dr.dial_rule_application,
                    },
                )
                row = _dial_rule_to_row(run, domain_row, tenant_id, dr)
                row.source_dialrule_id = synthetic_id
                session.add(row)
            else:
                seen_dialrule_ids.add(base_id)
                session.add(_dial_rule_to_row(run, domain_row, tenant_id, dr))
            referenced_did = _extract_did_from_match_to_uri(dr.dial_rule_matching_to_uri)
            if referenced_did and referenced_did not in captured_phonenumbers:
                _emit_warning(
                    warnings,
                    warning_code="DIAL_RULE_REFERENCES_UNCAPTURED_PHONENUMBER",
                    entity_type="dial_rule",
                    entity_id=dr.dialrule,
                    message=(
                        f"Dial rule {dr.dialrule} references DID "
                        f"{referenced_did} not in captured phonenumbers"
                    ),
                    raw_response={
                        "dial_rule_id": dr.dialrule,
                        "match_to_uri": dr.dial_rule_matching_to_uri,
                        "extracted_did": referenced_did,
                    },
                )

        # ----- Phase 2-iii: User capture (unified across service-codes) ----
        # Per Section 3.4 capture-chain. Tracks captured-ids across the
        # block for the 8 alignment-warning surfaces.
        captured_user_exts: set[str] = set()
        captured_user_login_usernames: set[str] = set()
        # ``addresses`` here is list[NSAddress] (Pydantic), not the DB rows.
        # NSAddress's field is ``emergency_address_id`` (no source_ prefix).
        captured_address_ids: set[str] = {a.emergency_address_id for a in addresses}
        captured_timeframe_names: set[str] = {tf.timeframe_name for tf in time_frames}
        # 2-iv enabling: accumulate standard users for the per-user
        # /devices iteration below. Touches the 2-iii loop only enough to
        # append into this local list inside the variant == "standard" branch.
        captured_standard_users: list[PreflightUser] = []

        # Phase 2-iv.2: accumulate user row objects in-memory for the
        # post-capture _derive_address_references pass. Captures ALL
        # variants (not just standard) — derivation iterates per user
        # and filters via D6 empty-string check on emergency_address_id.
        captured_user_rows: list[PreflightUser] = []
        user_listings = await client.list_users(mapping.source_domain)
        for sparse in user_listings:
            # D1: per-user detail fetch is load-bearing for compliance
            # (recording-configuration). N+1 cost banked in HANDOFF.
            detailed = await client.get_user(mapping.source_domain, sparse.user)
            variant = classify_user(detailed.raw)

            if variant == "unknown":
                _emit_warning(
                    warnings,
                    warning_code="UNKNOWN_SERVICE_CODE",
                    entity_type="user",
                    entity_id=detailed.user,
                    message=(
                        f"Unrecognized service-code {detailed.service_code!r} on user "
                        f"{detailed.user}; captured with is_destination_writable=false"
                    ),
                    raw_response=detailed.raw,
                )

            user_row = _user_to_row(
                run,
                domain_row,
                tenant_id,
                detailed,
                variant=variant,
                is_destination_writable=_writability_for(variant),
            )
            session.add(user_row)
            await session.flush()  # populate user_row.id for child FK
            captured_user_rows.append(user_row)  # Phase 2-iv.2 derivation input
            captured_user_exts.add(user_row.source_user_ext)
            captured_user_login_usernames.add(user_row.login_username)

            # User → emergency-address alignment
            if (
                user_row.emergency_address_id
                and user_row.emergency_address_id not in captured_address_ids
            ):
                _emit_warning(
                    warnings,
                    warning_code="USER_REFERENCES_UNCAPTURED_EMERGENCY_ADDRESS",
                    entity_type="user",
                    entity_id=user_row.source_user_ext,
                    message=(
                        f"User {user_row.source_user_ext} references "
                        f"emergency-address-id {user_row.emergency_address_id} "
                        "not in captured addresses"
                    ),
                    raw_response={
                        "source_user_ext": user_row.source_user_ext,
                        "emergency_address_id": user_row.emergency_address_id,
                    },
                )

            # Per-user answer rules — standard variant ONLY
            if variant == "standard":
                captured_standard_users.append(user_row)  # 2-iv enabling
                rules = await client.list_user_answer_rules(
                    mapping.source_domain, user_row.source_user_ext
                )
                for rule in rules:
                    session.add(_answer_rule_to_row(run, user_row, tenant_id, rule))
                    # Alignment: time-frame ref. "*" is benign builtin
                    # (case-sensitive exact match per Q1).
                    tf_ref = rule.source_time_frame_name
                    if tf_ref and tf_ref != "*" and tf_ref not in captured_timeframe_names:
                        _emit_warning(
                            warnings,
                            warning_code="ANSWER_RULE_REFERENCES_UNCAPTURED_TIMEFRAME",
                            entity_type="user_answer_rule",
                            entity_id=(f"{user_row.source_user_ext}#{rule.ordinal_priority}"),
                            message=(
                                f"Answer rule for user {user_row.source_user_ext} "
                                f"(priority {rule.ordinal_priority}) references "
                                f"time-frame {tf_ref!r} not in captured time-frames"
                            ),
                            raw_response=rule.raw,
                        )

        # ----- Phase 2-iii: AA discovery + 2-iii.5 menu-tree walks --------
        aas = await client.list_auto_attendants(mapping.source_domain)

        # Phase 2-iii.5: accumulate AA rows for _fetch_auto_attendant_tree's
        # child-prompt resolution (R2-L6). The dict keys on source_user_ext
        # per spec §6.11 AA identity model (used by
        # _lookup_child_starting_prompt inside the tree walk). The parallel
        # list preserves discovery-order iteration for the tree-walk loop
        # (clearer than relying on dict insertion-order semantics).
        captured_aa_by_user_ext: dict[str, PreflightAutoAttendant] = {}
        captured_aa_rows: list[PreflightAutoAttendant] = []
        # Cross-AA dedup tracker (Step 7 finding): one menu-node row per
        # (run, user_ext, prompt_id) per the UQ constraint. When a
        # (user, prompt) pair is reachable as both a discovery-list AA
        # root AND a recursion target, the FIRST walk captures the
        # subtree; subsequent walks short-circuit.
        captured_node_keys: set[tuple[str, str]] = set()

        for aa in aas:
            aa_row = _auto_attendant_to_row(run, domain_row, tenant_id, aa)
            session.add(aa_row)
            captured_aa_by_user_ext[aa_row.source_user_ext] = aa_row
            captured_aa_rows.append(aa_row)
            if aa.source_user_ext not in captured_user_exts:
                _emit_warning(
                    warnings,
                    warning_code="AA_REFERENCES_UNCAPTURED_USER",
                    entity_type="auto_attendant",
                    entity_id=aa.source_user_ext,
                    message=(
                        f"AA {aa.attendant_name!r} (user {aa.source_user_ext}) "
                        "not in captured users"
                    ),
                    raw_response=aa.raw,
                )
            for tf_name in aa.timeframes or []:
                if tf_name == "Default":  # case-sensitive exact match per Q1
                    continue
                if tf_name not in captured_timeframe_names:
                    _emit_warning(
                        warnings,
                        warning_code="AA_REFERENCES_UNCAPTURED_TIMEFRAME",
                        entity_type="auto_attendant",
                        entity_id=aa.source_user_ext,
                        message=(
                            f"AA {aa.attendant_name!r} references time-frame "
                            f"{tf_name!r} not in captured time-frames"
                        ),
                        raw_response={
                            "attendant_name": aa.attendant_name,
                            "source_user_ext": aa.source_user_ext,
                            "timeframe": tf_name,
                        },
                    )

        # Phase 2-iii.5: explicit flush so preflight_auto_attendant.id is
        # populated DB-side before tree walks reference it as FK.
        # PreflightAutoAttendant uses IdMixin's server_default-only UUID —
        # without flush, .id is None and menu-node rows' FK would NULL.
        await session.flush()

        # Phase 2-iii.5: tree walks run AFTER the full discovery loop so
        # captured_aa_by_user_ext contains every AA before any walk needs
        # to look up a child AA's starting_prompt. Per-AA atomicity per
        # HIGH #4: one failed tree walk does NOT abort other AAs or other
        # entity captures.
        #
        # S3-L6 run-level semantics: tree walks NEVER fail the run.
        # Individual tree-walk failures (transport, 5xx, timeout) surface
        # as AA_MENU_TREE_FETCH_FAILED warnings. Even if ALL AAs fail,
        # run.status remains "completed" with N warning entries. Tree
        # walks are best-effort enrichment of Phase 2-iii discovery, not
        # a run-blocking pass.
        for aa_row in captured_aa_rows:
            # S3-M1 guard: starting_prompt is nullable on both the
            # discovery Pydantic model and the ORM. Tree walks cannot
            # proceed without it (URL builder would produce
            # /.../autoattendants/None). Surface the gap as a
            # discovery-side data-completeness warning; the AA row
            # stays captured (Phase 2-iii unaffected); only the tree
            # walk is skipped.
            if aa_row.starting_prompt is None:
                _emit_warning(
                    warnings,
                    warning_code="AA_MISSING_STARTING_PROMPT",
                    entity_type="auto_attendant",
                    entity_id=aa_row.source_user_ext,
                    message=(
                        f"AA {aa_row.attendant_name!r} (user "
                        f"{aa_row.source_user_ext}) has no starting_prompt; "
                        f"menu tree cannot be fetched"
                    ),
                    raw_response={
                        "attendant_name": aa_row.attendant_name,
                        "source_user_ext": aa_row.source_user_ext,
                    },
                )
                continue
            await _fetch_auto_attendant_tree(
                run=run,
                domain_row=domain_row,
                tenant_id=tenant_id,
                aa_row=aa_row,
                session=session,
                client=client,
                captured_user_exts=captured_user_exts,
                captured_aa_by_user_ext=captured_aa_by_user_ext,
                captured_node_keys=captured_node_keys,
                warnings=warnings,
            )

        # ----- Phase 2-iii: Call queues + parks (list + N+1 detail) --------
        queues_sparse = await client.list_call_queues(mapping.source_domain)
        captured_callqueue_exts: set[str] = set()
        for q_sparse in queues_sparse:
            q_detail = await client.get_call_queue(mapping.source_domain, q_sparse.callqueue)
            session.add(_call_queue_to_row(run, domain_row, tenant_id, q_sparse, q_detail))
            captured_callqueue_exts.add(q_sparse.callqueue)
            if q_sparse.callqueue not in captured_user_exts:
                _emit_warning(
                    warnings,
                    warning_code="CALLQUEUE_MISSING_BACKING_USER",
                    entity_type="call_queue",
                    entity_id=q_sparse.callqueue,
                    message=(
                        f"Callqueue {q_sparse.description!r} "
                        f"(ext {q_sparse.callqueue}) has no backing user record "
                        "with service-code=system-queue"
                    ),
                    raw_response=q_sparse.raw,
                )

        # ----- Phase 2-iii: Agents (bulk endpoint, D3) --------------------
        agents = await client.list_agents(mapping.source_domain)
        for agent in agents:
            session.add(_agent_to_row(run, tenant_id, agent))
            if agent.callqueue not in captured_callqueue_exts:
                _emit_warning(
                    warnings,
                    warning_code="AGENT_REFERENCES_UNCAPTURED_CALLQUEUE",
                    entity_type="call_queue_agent",
                    entity_id=agent.callqueue_agent_id,
                    message=(
                        f"Agent {agent.callqueue_agent_id} references callqueue "
                        f"{agent.callqueue} not in captured callqueues"
                    ),
                    raw_response=agent.raw,
                )
            # Skip the user-reference check for offnet entries —
            # they're external phone numbers, not SIP users, and have
            # no login_username to compare. Only real agents are
            # expected to reference captured users.
            if (
                agent.login_username is not None
                and agent.login_username not in captured_user_login_usernames
            ):
                _emit_warning(
                    warnings,
                    warning_code="AGENT_REFERENCES_UNCAPTURED_USER",
                    entity_type="call_queue_agent",
                    entity_id=agent.callqueue_agent_id,
                    message=(
                        f"Agent {agent.callqueue_agent_id} references user "
                        f"{agent.login_username} not in captured users"
                    ),
                    raw_response=agent.raw,
                )

        # ----- Phase 2-iv block 1: Physical phone inventory --------------
        # /phones is domain-scoped. List payload is canonical — no detail
        # endpoint (Discipline 11). Accumulate MACs for the user-device
        # cross-binding check below.
        phones = await client.list_phones(mapping.source_domain)
        captured_phone_macs: set[str] = set()
        captured_phone_rows: list[PreflightPhone] = []
        for phone in phones:
            phone_row = await _phone_to_row(run, domain_row, tenant_id, phone)
            session.add(phone_row)
            captured_phone_rows.append(phone_row)
            if phone_row.device_provisioning_mac_address:
                captured_phone_macs.add(phone_row.device_provisioning_mac_address)

        # ----- Phase 2-iv block 2: Per-user SIP endpoints ----------------
        # /users/{ext}/devices fetched only for standard users (Section 1
        # D9 — TOD/AA/queue/park return empty arrays). Per-row warnings
        # emitted in-loop; once-per-domain Acrobits + cross-MAC binding
        # warnings emitted post-loop.
        captured_user_device_macs: set[str] = set()
        acrobits_domain_flag = False
        # Phase 2-iv.2: accumulate user_device row objects in-memory for
        # the post-capture _derive_address_references pass. Captures only
        # devices for standard users (TOD/AA/queue/park don't trigger
        # the /devices fetch per Section 1 D9).
        captured_user_device_rows: list[PreflightUserDevice] = []

        for user_row in captured_standard_users:
            devices = await client.list_user_devices(
                mapping.source_domain, user_row.source_user_ext
            )
            for d in devices:
                variant = classify_device_endpoint(
                    device=d.device,
                    mac=d.device_provisioning_mac_address,
                    ua=d.device_sip_registration_user_agent,
                    reg_state=d.device_sip_registration_state,
                    login_username=d.login_username,
                )
                is_writable = _writability_for_device_endpoint(variant)

                device_row = await _user_device_to_row(
                    run,
                    user_row,
                    tenant_id,
                    d,
                    variant=variant,
                    is_destination_writable=is_writable,
                )
                session.add(device_row)
                captured_user_device_rows.append(device_row)  # Phase 2-iv.2 derivation input

                if d.device_provisioning_mac_address:
                    captured_user_device_macs.add(d.device_provisioning_mac_address)

                # 1. UNKNOWN_ENDPOINT_USER_AGENT (warning)
                if variant == UNKNOWN_ENDPOINT:
                    _emit_warning(
                        warnings,
                        warning_code="UNKNOWN_ENDPOINT_USER_AGENT",
                        entity_type="user_device",
                        entity_id=f"{user_row.source_user_ext}#{d.device}",
                        message=(
                            f"Unrecognized device-sip-registration-user-agent "
                            f"{d.device_sip_registration_user_agent!r} on device "
                            f"{d.device}; captured with is_destination_writable=false"
                        ),
                        raw_response=d.model_dump(by_alias=True),
                    )

                # 2. USER_DEVICE_REFERENCES_UNCAPTURED_PHONE (warning) —
                # only active/inactive (ghost has MAC null by definition).
                if variant in (PHYSICAL_PHONE_ACTIVE, PHYSICAL_PHONE_INACTIVE):
                    mac = d.device_provisioning_mac_address
                    if mac and mac not in captured_phone_macs:
                        _emit_warning(
                            warnings,
                            warning_code="USER_DEVICE_REFERENCES_UNCAPTURED_PHONE",
                            entity_type="user_device",
                            entity_id=f"{user_row.source_user_ext}#{d.device}",
                            message=(
                                f"Device {d.device} (MAC {mac}) on user "
                                f"{user_row.source_user_ext} not in captured "
                                "/phones for this domain"
                            ),
                            raw_response={
                                "source_user_ext": user_row.source_user_ext,
                                "device": d.device,
                                "device_provisioning_mac_address": mac,
                                "classify_endpoint_type": variant,
                            },
                        )

                # 3. STALE_PHYSICAL_PHONE_GHOST_DETECTED (info) —
                # dynamic message per Section 3 ghost-warning refinement.
                if variant == PHYSICAL_PHONE_GHOST:
                    rs_norm = (d.device_sip_registration_state or "").strip().lower()
                    ghost_anomaly = (
                        "MAC is null and registration state was 'registered', "
                        "which is unusual and should be reviewed"
                        if rs_norm == "registered"
                        else "MAC is null and reg_state is not 'registered'"
                    )
                    _emit_warning(
                        warnings,
                        warning_code="STALE_PHYSICAL_PHONE_GHOST_DETECTED",
                        entity_type="user_device",
                        entity_id=f"{user_row.source_user_ext}#{d.device}",
                        message=(
                            f"Ghost device {d.device} on user "
                            f"{user_row.source_user_ext}: hardware UA "
                            f"{d.device_sip_registration_user_agent!r}; "
                            f"{ghost_anomaly}. Phase 3 captures for audit "
                            "only, does not recreate."
                        ),
                        raw_response=d.model_dump(by_alias=True),
                    )

                # 4. USER_DEVICE_E911_REFERENCES_UNCAPTURED_ADDRESS (warning)
                if d.emergency_address_id and d.emergency_address_id not in captured_address_ids:
                    _emit_warning(
                        warnings,
                        warning_code="USER_DEVICE_E911_REFERENCES_UNCAPTURED_ADDRESS",
                        entity_type="user_device",
                        entity_id=f"{user_row.source_user_ext}#{d.device}",
                        message=(
                            f"Device {d.device} on user {user_row.source_user_ext} "
                            f"references per-device emergency-address-id "
                            f"{d.emergency_address_id} not in captured addresses"
                        ),
                        raw_response={
                            "source_user_ext": user_row.source_user_ext,
                            "device": d.device,
                            "emergency_address_id": d.emergency_address_id,
                        },
                    )

                # 5. Acrobits domain-flag (once-per-domain emission post-loop)
                if variant == ACROBITS_SOFTPHONE:
                    acrobits_domain_flag = True

        # 6. ACROBITS_DOMAIN_REQUIRES_PROVISIONING (info) — once per domain
        if acrobits_domain_flag:
            _emit_warning(
                warnings,
                warning_code="ACROBITS_DOMAIN_REQUIRES_PROVISIONING",
                entity_type="domain",
                entity_id=mapping.source_domain,
                message=(
                    f"Domain {mapping.source_domain} has Acrobits softphone "
                    "endpoints captured. Phase 3 must trigger domain-level "
                    "'provision all destination endpoints' after user creation."
                ),
                raw_response={"source_domain": mapping.source_domain},
            )

        # 7. PHONE_HAS_NO_USER_DEVICE_BINDING (info)
        for phone_row in captured_phone_rows:
            mac = phone_row.device_provisioning_mac_address
            if mac and mac not in captured_user_device_macs:
                _emit_warning(
                    warnings,
                    warning_code="PHONE_HAS_NO_USER_DEVICE_BINDING",
                    entity_type="phone",
                    entity_id=mac,
                    message=(
                        f"Phone with MAC {mac} on domain {mapping.source_domain} "
                        "has no /users/{ext}/devices row binding to it. Common "
                        "when phone is provisioned but no user registration is "
                        "active; Phase 3 still recreates the phone."
                    ),
                    raw_response={"device_provisioning_mac_address": mac},
                )

        # ----- Phase 2-iv.2: address reference derivation ---------------
        # Runs AFTER all capture blocks; depends on preflight_address being
        # flushed (explicit flush after the address loop earlier in this
        # function). Emits 2 new warning codes (ADDRESS_REFERENCED_BUT_
        # UNCAPTURED, DUPLICATE_ADDRESS_RECORDED) into the same warnings
        # list as Phase 2-iii / 2-iv warnings. Coexists with the legacy
        # USER_DEVICE_E911_REFERENCES_UNCAPTURED_ADDRESS warning above
        # (per Section 1 D9).
        await _derive_address_references(
            run=run,
            tenant_id=tenant_id,
            domain_row=domain_row,
            session=session,
            captured_addresses=captured_address_rows,
            captured_users=captured_user_rows,
            captured_user_devices=captured_user_device_rows,
            warnings=warnings,
        )

        run.warnings = warnings

        run.status = "completed"
        run.completed_at = datetime.now(UTC)
        await session.flush()
        return run
    except NetSapiensError as exc:
        run.status = "failed"
        run.error_message = f"{type(exc).__name__}: {exc}"
        run.completed_at = datetime.now(UTC)
        await session.flush()
        # Re-raise so the route maps to the right HTTP status code.
        raise


async def get_run_with_details(
    session: AsyncSession,
    run_id: UUID,
) -> PreflightRunCapture:
    """Load a run plus its captured child rows, tenant-scoped.

    Returns a ``PreflightRunCapture`` dataclass (replaces the 12-tuple
    from prior sub-phases — future sub-phases extend by adding fields,
    not growing tuples). See Section 6.1.2.
    """
    run = await session.scalar(select(PreflightRun).where(PreflightRun.id == run_id))
    if run is None:
        return PreflightRunCapture(run=None, domain=None)
    domain = await session.scalar(
        select(PreflightDomain).where(PreflightDomain.preflight_run_id == run.id)
    )
    addresses = list(
        await session.scalars(
            select(PreflightAddress)
            .where(PreflightAddress.preflight_run_id == run.id)
            .order_by(PreflightAddress.is_domain_default.desc(), PreflightAddress.address_name)
        )
    )
    time_frames = list(
        await session.scalars(
            select(PreflightTimeFrame)
            .where(PreflightTimeFrame.preflight_run_id == run.id)
            .order_by(PreflightTimeFrame.timeframe_name)
        )
    )
    days_of_week_entries = list(
        await session.scalars(
            select(PreflightTimeFrameDaysOfWeek)
            .where(PreflightTimeFrameDaysOfWeek.preflight_run_id == run.id)
            .order_by(PreflightTimeFrameDaysOfWeek.preflight_time_frame_id)
        )
    )
    phone_numbers = list(
        await session.scalars(
            select(PreflightPhoneNumber)
            .where(PreflightPhoneNumber.preflight_run_id == run.id)
            .order_by(PreflightPhoneNumber.phonenumber)
        )
    )
    dial_rules = list(
        await session.scalars(
            select(PreflightDialRule)
            .where(PreflightDialRule.preflight_run_id == run.id)
            .order_by(PreflightDialRule.priority)
        )
    )
    # Phase 2-iii additions
    users = list(
        await session.scalars(
            select(PreflightUser)
            .where(PreflightUser.preflight_run_id == run.id)
            .order_by(PreflightUser.source_user_ext)
        )
    )
    user_answer_rules = list(
        await session.scalars(
            select(PreflightUserAnswerRule)
            .where(PreflightUserAnswerRule.preflight_run_id == run.id)
            .order_by(
                PreflightUserAnswerRule.preflight_user_id,
                PreflightUserAnswerRule.ordinal_priority,
            )
        )
    )
    auto_attendants = list(
        await session.scalars(
            select(PreflightAutoAttendant)
            .where(PreflightAutoAttendant.preflight_run_id == run.id)
            .order_by(PreflightAutoAttendant.source_user_ext)
        )
    )
    call_queues = list(
        await session.scalars(
            select(PreflightCallQueue)
            .where(PreflightCallQueue.preflight_run_id == run.id)
            .order_by(PreflightCallQueue.source_callqueue_ext)
        )
    )
    call_queue_agents = list(
        await session.scalars(
            select(PreflightCallQueueAgent)
            .where(PreflightCallQueueAgent.preflight_run_id == run.id)
            .order_by(
                PreflightCallQueueAgent.source_callqueue_ext,
                PreflightCallQueueAgent.callqueue_agent_id,
            )
        )
    )
    # Phase 2-iv additions
    phones = list(
        await session.scalars(
            select(PreflightPhone)
            .where(PreflightPhone.preflight_run_id == run.id)
            .order_by(PreflightPhone.device_provisioning_mac_address)
        )
    )
    user_devices = list(
        await session.scalars(
            select(PreflightUserDevice)
            .where(PreflightUserDevice.preflight_run_id == run.id)
            .order_by(
                PreflightUserDevice.preflight_user_id,
                PreflightUserDevice.device,
            )
        )
    )
    # Phase 2-iv.2 additions
    # ORDER BY per §3.7: group by parent address, then by scope within
    # each address — deterministic for snapshot diffing in tests.
    address_references = list(
        await session.scalars(
            select(PreflightAddressReference)
            .where(PreflightAddressReference.preflight_run_id == run.id)
            .order_by(
                PreflightAddressReference.preflight_address_id,
                PreflightAddressReference.reference_scope,
            )
        )
    )
    # Phase 2-iii.5 additions
    # Three-key sort produces deterministic tree-walkable output:
    # (1) preflight_auto_attendant_id groups all nodes for one AA;
    # (2) depth ensures root (depth=0) precedes children within each
    #     AA group regardless of NULL-sort defaults;
    # (3) parent_option_key provides stable sibling ordering at
    #     depth >= 1 (all non-NULL at that level).
    # Phase 3 reconstruction reads in this order to rebuild the tree
    # without recursive CTE.
    auto_attendant_menu_nodes = list(
        await session.scalars(
            select(PreflightAutoAttendantMenuNode)
            .where(PreflightAutoAttendantMenuNode.preflight_run_id == run.id)
            .order_by(
                PreflightAutoAttendantMenuNode.preflight_auto_attendant_id,
                PreflightAutoAttendantMenuNode.depth,
                PreflightAutoAttendantMenuNode.parent_option_key,
            )
        )
    )
    return PreflightRunCapture(
        run=run,
        domain=domain,
        addresses=addresses,
        time_frames=time_frames,
        days_of_week_entries=days_of_week_entries,
        phone_numbers=phone_numbers,
        dial_rules=dial_rules,
        users=users,
        user_answer_rules=user_answer_rules,
        auto_attendants=auto_attendants,
        call_queues=call_queues,
        call_queue_agents=call_queue_agents,
        phones=phones,
        user_devices=user_devices,
        address_references=address_references,
        auto_attendant_menu_nodes=auto_attendant_menu_nodes,
    )
