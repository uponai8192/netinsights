"""Phase 3-MVP address writer per Section 1 §1.2.2.

WRITE_ORDER position 2. Creates the domain's E911 / location address
records on the destination.

Idempotency (D4): the captured ``emergency-address-id`` is replayed
on create (the destination accepts an explicit id), so it is also
the destination id. Read-first is a list-and-match on
``emergency-address-id`` — ``address-name`` is NOT unique (abc has
7 addresses all named "ABC Refrigeration"). Replaying the id also
keeps the domain / user ``emergency-address-id`` references valid.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.engine.netsapiens.client import NetSapiensClient
from app.engine.netsapiens.errors import NetSapiensError
from app.engine.netsapiens.paths import addresses_path
from app.models.preflight_address import PreflightAddress
from app.models.preflight_address_reference import PreflightAddressReference
from app.services.migration._helpers import extract_list, record_mapping
from app.services.migration._warnings import emit_warning


def _physical_key(addr: PreflightAddress) -> tuple[str, str, str, str] | None:
    """Tuple of normalized physical-address fields, or ``None`` when all
    physical fields are blank.

    Used by ``filter_duplicate_addresses`` to detect captured rows that
    point at the same physical location. A return of ``None`` means the
    address has no physical content (e.g., a caller-id E911 endpoint
    where the "address" is the phone number itself) — those are always
    kept, never collapsed into a "blank" bucket."""
    fields = (
        (addr.address_line_1 or "").strip().upper(),
        (addr.address_city or "").strip().upper(),
        (addr.address_state_province_abbreviation or "").strip().upper(),
        (addr.address_postal_code or "").strip(),
    )
    if not any(fields):
        return None
    return fields


def _scope_priority(addr: PreflightAddress) -> int:
    """Pick-order when multiple addresses share a physical location.

    Lower number = higher priority (preferred to keep). Live-surfaced
    2026-06-03 on abcrefrigeration: source had 8 addresses at the same
    physical address, including ONE domain-default (user="*") and
    several per-device (user="<ext>") rows. First-seen dedup kept a
    per-device row and dropped the domain-default, so the destination's
    "Emergency Addresses" tab (which lists user="*" rows only) ended
    up empty — operator saw endpoints in the "Emergency Endpoints" tab
    but no domain-default for E911 routing.

    Priority order:
      0 — domain-default (user="*" or no user) — needed for "Emergency
          Addresses" tab + per-user E911 inheritance fallback.
      1 — caller-id endpoint (user="address_endpoint") — needed for
          the "Emergency Endpoints" tab.
      2 — per-user / per-device (user="<ext>") — usually redundant
          since users inherit from the domain-default."""
    user = (addr.source_user_id or "").strip()
    if user in ("", "*"):
        return 0
    if user == "address_endpoint":
        return 1
    return 2


def filter_duplicate_addresses(
    addresses: list[PreflightAddress],
) -> tuple[list[PreflightAddress], list[PreflightAddress]]:
    """Split ``addresses`` into ``(kept, duplicates)`` by physical address.

    Source NetSapiens accumulates per-device address records over time:
    each time a device is re-provisioned at the same physical location,
    a new ``emergency-address-id`` may be allocated rather than reusing
    the existing one. The destination only needs ONE record per physical
    address — destination devices resolve their E911 via user-level
    inheritance (the per-device emergency-address-id is NOT written by
    device.py), so the duplicates are pure dead rows.

    Dedup key is the normalized (line-1, city, state, postal) tuple.
    When multiple addresses share a key, the one with the highest
    ``_scope_priority`` wins (domain-default beats endpoint beats per-
    user) — this guarantees the destination's "Emergency Addresses"
    tab gets populated when the source has any domain-default row at
    that location. Addresses with all-blank physical fields (e.g.,
    caller-id endpoints whose "address" is the phone number itself)
    are always kept — never collapsed.

    Live-surfaced on Atlantech myvoip 2026-05-26: 8 device-only address
    rows all pointed to the same office (280 WOODCREEK LN, FAYETTEVILLE,
    GA). User 202 alone had 5 duplicate copies. Then 2026-06-03 on
    abcrefrigeration: same physical-collision pattern but with a
    domain-default mixed in, exposing the first-seen-wins bug."""
    # Group addresses by physical key first, then pick the highest-
    # priority row from each group. Rows with no physical key (no
    # address fields) bypass dedup entirely.
    keyed: dict[tuple[str, str, str, str], list[PreflightAddress]] = {}
    kept: list[PreflightAddress] = []
    duplicates: list[PreflightAddress] = []
    for addr in addresses:
        key = _physical_key(addr)
        if key is None:
            kept.append(addr)
            continue
        keyed.setdefault(key, []).append(addr)
    for group in keyed.values():
        group.sort(key=_scope_priority)
        kept.append(group[0])
        duplicates.extend(group[1:])
    return kept, duplicates


def filter_orphan_addresses(
    addresses: list[PreflightAddress],
    address_references: list[PreflightAddressReference],
) -> tuple[list[PreflightAddress], list[PreflightAddress]]:
    """Split ``addresses`` into ``(kept, orphan)`` lists.

    An address is orphan when no non-``orphan`` reference points to it
    — i.e., nothing in the ``domain`` / ``user`` / ``device`` /
    ``caller_id`` scopes references it. Orphan addresses are captured
    on the source for audit completeness (the capture's Step-4 orphan
    sweep emits a row so the address row doesn't vanish from the
    references table) but should NOT be migrated — they would create
    dead rows on the destination with zero E911-routing value.

    Live-surfaced on Atlantech myvoip 2026-05-26: 2 of 12 captured
    source addresses were orphan-only and got migrated as dead rows
    that no user, device, or caller-id endpoint references."""
    referenced_ids = {
        ref.source_emergency_address_id
        for ref in address_references
        if ref.reference_scope != "orphan"
    }
    kept = [a for a in addresses if a.source_emergency_address_id in referenced_ids]
    orphans = [a for a in addresses if a.source_emergency_address_id not in referenced_ids]
    return kept, orphans


async def write_address(
    *,
    session: AsyncSession,
    migration_run_id: UUID,
    tenant_id: UUID,
    dest_domain: str,
    address: PreflightAddress,
    destination_client: NetSapiensClient,
) -> tuple[str, str]:
    """Create (or skip) one destination address. Returns ``(id, action)``.

    The recorded destination id is the (replayed) ``emergency-address-id``.
    """
    path = addresses_path(dest_domain)
    src_id = address.source_emergency_address_id
    body = await destination_client._request_json("GET", path)
    for item in extract_list(body, "addresses"):
        if item.get("emergency-address-id") == src_id:
            await record_mapping(
                session,
                tenant_id=tenant_id,
                migration_run_id=migration_run_id,
                source_entity_type="address",
                source_entity_id=src_id,
                destination_entity_id=src_id,
                idempotency_action="skipped_exists",
            )
            return src_id, "skipped_exists"

    # Operator-verified 2-step create flow (2026-06-03):
    #   1) POST /domains/{D}/addresses/validate  with DASHED field
    #      names + raw address fields. Returns the parsed +
    #      validated address-formatted-pidflo struct (with HouseNumber,
    #      StreetName, ValidationStatus, etc.) — the create step won't
    #      accept the raw string pidflo we captured from the source.
    #   2) POST /domains/{D}/addresses           with UNDERSCORED field
    #      names + envelope (object/action/controller/format/apiVer) +
    #      the validated pidflo struct from step 1.
    #
    # ``user`` defaults to ``*`` (domain-default) — needed so the row
    # lands in the destination's "Emergency Addresses" tab. Per-user
    # / endpoint rows keep their explicit user value.
    user_field = address.source_user_id or "*"
    validate_body: dict[str, object] = {
        "domain": dest_domain,
        "object": "address",
        "singular": 1,
        "action": "validate",
        "http_method": "POST",
        "controller": "addresses",
        "format": "json",
        "apiVer": "v2",
        "emergency-address-id": src_id,
        "address-name": address.address_name or "",
        "caller-id-number": address.caller_name or "",
        "address-line-1": address.address_line_1 or "",
        "address-line-2": address.address_line_2 or "",
        "address-city": address.address_city or "",
        "address-state-province-abbreviation": address.address_state_province_abbreviation or "",
        "address-postal-code": address.address_postal_code or "",
        "address-country-abbreviation": address.address_country_abbreviation or "",
        "address-location-description": address.address_location_description or "",
    }
    if address.address_formatted_pidflo:
        validate_body["address-formatted-pidflo"] = address.address_formatted_pidflo
    if address.carrier:
        validate_body["address-provisioned-carrier-name"] = address.carrier

    validated_pidflo: object | None = None
    try:
        validate_resp = await destination_client._request_json(
            "POST", f"{path}/validate", json_body=validate_body
        )
        # The validate response returns the parsed pidflo struct under
        # the same ``address-formatted-pidflo`` key. Use it verbatim on
        # the create — that's the format the create endpoint expects.
        if isinstance(validate_resp, dict):
            validated_pidflo = validate_resp.get("address-formatted-pidflo")
    except NetSapiensError as exc:
        emit_warning(
            f"address {src_id}: validate POST returned {exc.status_code} "
            f"({exc}). Will attempt create with the raw captured pidflo "
            f"string anyway; the destination may reject the row."
        )

    payload: dict[str, object] = {
        "object": "address",
        "domain": dest_domain,
        "singular": 0,
        "address_id": src_id,
        "address_name": address.address_name or "",
        "callid_nmbr": address.caller_name or "",
        "address_line_1": address.address_line_1 or "",
        "address_line_2": address.address_line_2 or "",
        "city": address.address_city or "",
        "state_code": address.address_state_province_abbreviation or "",
        "zip": address.address_postal_code or "",
        "country_code": address.address_country_abbreviation or "",
        "location": address.address_location_description or "",
        "carrier": address.carrier or "",
        "public_ip": address.ip_address_public or "",
        "user": user_field,
        "action": "create",
        "controller": "addresses",
        "format": "json",
        "apiVer": "v2",
    }
    # Prefer the validated pidflo struct (from step 1); fall back to
    # the raw captured string only if validate didn't return one.
    if validated_pidflo is not None:
        payload["address-formatted-pidflo"] = validated_pidflo
    elif address.address_formatted_pidflo:
        payload["address-formatted-pidflo"] = address.address_formatted_pidflo
    try:
        resp = await destination_client._request_json("POST", path, json_body=payload)
    except NetSapiensError as exc:
        # 409 conflict means the row already exists on the destination
        # but the read-first GET didn't surface it. Live-surfaced on
        # Atlantech myvoip 2026-05-26: the GET /addresses listing only
        # returns rows in the portal's "Emergency Addresses" tab — it
        # excludes "Emergency Endpoints" (user="address_endpoint"
        # rows). When the writer re-runs for a caller-ID endpoint that
        # already exists, the read-first match misses and the POST
        # 409s. Treat as ``skipped_exists`` — same defensive pattern
        # as the createuser 404-on-success quirk.
        if exc.status_code == 409:
            await record_mapping(
                session,
                tenant_id=tenant_id,
                migration_run_id=migration_run_id,
                source_entity_type="address",
                source_entity_id=src_id,
                destination_entity_id=src_id,
                idempotency_action="skipped_exists",
            )
            return src_id, "skipped_exists"
        raise
    dest_id = src_id
    if isinstance(resp, dict) and resp.get("emergency-address-id"):
        dest_id = resp["emergency-address-id"]

    # Verify the address actually landed (silent-fail defense). Live-
    # surfaced 2026-06-03 on abcrefrigeration: POSTs returned 2xx but
    # GET /domains/{D}/addresses came back empty. Re-read and warn so
    # the operator sees the silent drop instead of finding an empty
    # E911 dropdown after migration completes.
    #
    # Two trust shortcuts to suppress false positives (2026-06-17):
    #
    # (a) Trust the POST response when it echoes a ``uid`` field. Live-
    #     surfaced on 123medicaltransport: per-user override rows
    #     (user="<ext>") AND endpoint rows (user="address_endpoint")
    #     came back with ``uid: "<user>@<domain>"`` from the create,
    #     proving the row was written — but the GET /addresses listing
    #     surfaces ONLY the "Emergency Addresses" tab (user="*" /
    #     domain-default rows), so the verify_ids check false-warned
    #     every endpoint and per-user override row.
    #
    # (b) Skip the verify entirely for known-non-listed scopes
    #     (user="address_endpoint" lives in the Emergency Endpoints
    #     tab; user="<ext>" lives in a per-user override surface). If
    #     the POST didn't echo a uid for those AND nothing landed in
    #     the addresses listing, that's still a silent drop worth
    #     warning about, but only for domain-default writes.
    post_echoed_uid = isinstance(resp, dict) and bool(resp.get("uid"))
    scope_is_listed = payload.get("user") in ("", "*", None)
    if not post_echoed_uid and scope_is_listed:
        try:
            verify_body = await destination_client._request_json("GET", path)
            verify_ids = {
                item.get("emergency-address-id") for item in extract_list(verify_body, "addresses")
            }
            if dest_id not in verify_ids:
                emit_warning(
                    f"address {src_id}: POST returned 2xx but the address is NOT in the "
                    f"destination /addresses listing on re-read. POST body sent={payload!r} "
                    f"POST response={resp!r}. MANUAL ACTION: add this emergency address "
                    f"by hand in the destination portal's Inventory → Emergency Addresses."
                )
        except NetSapiensError as verify_exc:
            emit_warning(
                f"address {src_id}: POST succeeded but verify-GET failed "
                f"({verify_exc}). May or may not have landed."
            )

    await record_mapping(
        session,
        tenant_id=tenant_id,
        migration_run_id=migration_run_id,
        source_entity_type="address",
        source_entity_id=src_id,
        destination_entity_id=dest_id,
        idempotency_action="created",
    )
    return dest_id, "created"
