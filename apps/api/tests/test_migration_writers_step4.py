"""Phase 3-MVP Step 4 — smoke tests for the WRITE_ORDER position 2-7 writers.

One create-path test per entity (address, time_frame, dial_plan,
dial_rule, user, phone_number) against a stateful fake destination
client. Source ORM rows are constructed transient (never flushed) —
the writers read their attributes directly and only ``record_mapping``
touches the DB.

The skipped-exists paths are exercised live by the Step 4 verification
(which re-runs the migration twice).
"""

from __future__ import annotations

from uuid import uuid4

from app.engine.netsapiens.errors import NetSapiensNotFound
from app.models.preflight_address import PreflightAddress
from app.models.preflight_address_reference import PreflightAddressReference
from app.models.preflight_dial_rule import PreflightDialRule
from app.models.preflight_phone_number import PreflightPhoneNumber
from app.models.preflight_time_frame import PreflightTimeFrame
from app.models.preflight_time_frame_days_of_week import PreflightTimeFrameDaysOfWeek
from app.models.preflight_user import PreflightUser
from app.services.migration._helpers import get_destination_id
from app.services.migration.address import (
    filter_duplicate_addresses,
    filter_orphan_addresses,
    write_address,
)
from app.services.migration.dial_plan import write_dial_plan
from app.services.migration.dial_rule import write_dial_rule
from app.services.migration.phone_number import write_phone_number
from app.services.migration.time_frame import write_time_frame
from app.services.migration.user import write_user
from tests.test_migration_helpers import _seed_run

_DEST = "abcrefrigeration.com.myvoip"


class _FakeClient:
    """Stateful fake NetSapiensClient.

    ``get_raises=True`` makes every GET raise NetSapiensNotFound (the
    read-first 404 branch for get-by-key writers); otherwise GET
    returns an empty list (a 200 with no matching rows, used by the
    list-and-match writers and as the dial-plan existence check).
    POST and PUT always return an empty JSON object; ``put_body``
    captures the last PUT's json body.
    """

    def __init__(
        self,
        *,
        get_raises: bool = False,
        post_put_get_response: dict | None = None,
    ) -> None:
        self._get_raises = get_raises
        # Optional response for GETs that occur after the first PUT —
        # the user-writer's post-password verify GET expects a dict
        # with ``account-status``. Tests that exercise write_user pass
        # ``{"account-status": "active"}`` here. Default ``None`` →
        # the fallback ``[]`` (legacy list-shaped GET) is returned.
        self._post_put_get_response = post_put_get_response
        self.calls: list[tuple[str, str]] = []
        self.put_body: dict | None = None
        self._seen_put = False

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        json_body: dict | None = None,
    ):
        self.calls.append((method, path))
        if method == "PUT":
            self.put_body = json_body
            self._seen_put = True
        if method in ("POST", "PUT"):
            return {}
        if self._get_raises and not self._seen_put:
            raise NetSapiensNotFound(f"GET {path} returned 404", status_code=404)
        if self._seen_put and self._post_put_get_response is not None:
            return self._post_put_get_response
        return []


def _ref(src_id: str, scope: str) -> PreflightAddressReference:
    """Transient reference row — only the fields the orphan filter
    reads (source_emergency_address_id + reference_scope) need a value."""
    return PreflightAddressReference(
        source_emergency_address_id=src_id,
        reference_scope=scope,
        referencing_entity_type=scope if scope != "orphan" else "none",
    )


def test_filter_orphan_addresses_splits_referenced_from_orphans():
    """Live probe 2026-05-26 on Atlantech myvoip showed 2 of 12
    captured source addresses were orphan-only (no user / device /
    domain / caller_id references). Those should NOT be migrated —
    they create dead rows on the destination."""
    main_office = PreflightAddress(source_emergency_address_id="a-main")
    remote_device = PreflightAddress(source_emergency_address_id="a-remote")
    orphan_a = PreflightAddress(source_emergency_address_id="a-orphan-1")
    orphan_b = PreflightAddress(source_emergency_address_id="a-orphan-2")
    refs = [
        _ref("a-main", "domain"),
        _ref("a-main", "user"),
        _ref("a-main", "device"),
        _ref("a-remote", "device"),
        _ref("a-orphan-1", "orphan"),
        _ref("a-orphan-2", "orphan"),
    ]
    kept, orphans = filter_orphan_addresses([main_office, remote_device, orphan_a, orphan_b], refs)
    kept_ids = sorted(a.source_emergency_address_id for a in kept)
    orphan_ids = sorted(a.source_emergency_address_id for a in orphans)
    assert kept_ids == ["a-main", "a-remote"]
    assert orphan_ids == ["a-orphan-1", "a-orphan-2"]


def test_filter_orphan_addresses_keeps_caller_id_endpoint():
    """The E911 caller-id endpoint (modeled by NetSapiens as an address
    record with reference_scope=caller_id) is NOT an orphan — the
    destination needs it for 911 callback routing."""
    caller_id_addr = PreflightAddress(source_emergency_address_id="8336986471")
    refs = [_ref("8336986471", "caller_id")]
    kept, orphans = filter_orphan_addresses([caller_id_addr], refs)
    assert [a.source_emergency_address_id for a in kept] == ["8336986471"]
    assert orphans == []


def test_filter_orphan_addresses_empty_inputs():
    kept, orphans = filter_orphan_addresses([], [])
    assert kept == []
    assert orphans == []


def test_filter_duplicate_addresses_dedupes_by_physical_address():
    """Live probe 2026-05-26 on Atlantech myvoip: 8 captured source
    addresses all pointed at the same office (280 WOODCREEK LN,
    FAYETTEVILLE, GA) — duplicates accumulated as devices got
    re-provisioned over time. First-seen wins; duplicates skipped."""
    canonical = PreflightAddress(
        source_emergency_address_id="a-main",
        address_line_1="280 WOODCREEK LN",
        address_city="FAYETTEVILLE",
        address_state_province_abbreviation="GA",
        address_postal_code="30214",
    )
    dup_a = PreflightAddress(
        source_emergency_address_id="a-dup-1",
        address_line_1="280 WOODCREEK LN",
        address_city="FAYETTEVILLE",
        address_state_province_abbreviation="GA",
        address_postal_code="30214",
    )
    dup_b = PreflightAddress(
        source_emergency_address_id="a-dup-2",
        address_line_1="280 WOODCREEK LN",
        address_city="FAYETTEVILLE",
        address_state_province_abbreviation="GA",
        address_postal_code="30214",
    )
    remote_worker = PreflightAddress(
        source_emergency_address_id="a-remote",
        address_line_1="123 OAK STREET",
        address_city="ATLANTA",
        address_state_province_abbreviation="GA",
        address_postal_code="30308",
    )
    kept, duplicates = filter_duplicate_addresses([canonical, dup_a, dup_b, remote_worker])
    assert sorted(a.source_emergency_address_id for a in kept) == ["a-main", "a-remote"]
    assert sorted(a.source_emergency_address_id for a in duplicates) == ["a-dup-1", "a-dup-2"]


def test_filter_duplicate_addresses_prefers_domain_default():
    """Live-surfaced 2026-06-03 on abcrefrigeration: source had a
    domain-default address (user="*") at the same physical location as
    several per-device addresses. First-seen-wins kept a per-device
    row and dropped the domain-default, leaving the destination's
    "Emergency Addresses" tab empty even though endpoints landed.

    Priority order: domain-default (user="" or "*") beats endpoint
    (user="address_endpoint") beats per-user (user="<ext>")."""
    per_device = PreflightAddress(
        source_emergency_address_id="a-dev",
        source_user_id="221",
        address_line_1="100 Main St",
        address_city="A",
        address_state_province_abbreviation="GA",
        address_postal_code="30000",
    )
    endpoint = PreflightAddress(
        source_emergency_address_id="a-end",
        source_user_id="address_endpoint",
        address_line_1="100 Main St",
        address_city="A",
        address_state_province_abbreviation="GA",
        address_postal_code="30000",
    )
    domain_default = PreflightAddress(
        source_emergency_address_id="a-domain",
        source_user_id="*",
        address_line_1="100 Main St",
        address_city="A",
        address_state_province_abbreviation="GA",
        address_postal_code="30000",
    )
    # Input order intentionally puts the domain-default LAST to confirm
    # priority — not insertion order — drives the keep.
    kept, dups = filter_duplicate_addresses([per_device, endpoint, domain_default])
    assert [a.source_emergency_address_id for a in kept] == ["a-domain"]
    assert sorted(a.source_emergency_address_id for a in dups) == ["a-dev", "a-end"]


def test_filter_duplicate_addresses_prefers_endpoint_over_per_user():
    """When there's no domain-default in the group, the endpoint wins
    over per-user rows (it's needed for the Emergency Endpoints tab)."""
    per_device = PreflightAddress(
        source_emergency_address_id="a-dev",
        source_user_id="221",
        address_line_1="200 Main St",
        address_city="A",
        address_state_province_abbreviation="GA",
        address_postal_code="30000",
    )
    endpoint = PreflightAddress(
        source_emergency_address_id="a-end",
        source_user_id="address_endpoint",
        address_line_1="200 Main St",
        address_city="A",
        address_state_province_abbreviation="GA",
        address_postal_code="30000",
    )
    kept, dups = filter_duplicate_addresses([per_device, endpoint])
    assert [a.source_emergency_address_id for a in kept] == ["a-end"]
    assert [a.source_emergency_address_id for a in dups] == ["a-dev"]


def test_filter_duplicate_addresses_normalizes_case_and_whitespace():
    """Same address with different casing / surrounding whitespace
    should still dedupe — operator entry isn't case-perfect."""
    a = PreflightAddress(
        source_emergency_address_id="a-1",
        address_line_1="280 woodcreek ln",
        address_city="fayetteville",
        address_state_province_abbreviation="ga",
        address_postal_code="30214",
    )
    b = PreflightAddress(
        source_emergency_address_id="a-2",
        address_line_1="  280 WOODCREEK LN  ",
        address_city="FAYETTEVILLE",
        address_state_province_abbreviation="GA",
        address_postal_code=" 30214 ",
    )
    kept, duplicates = filter_duplicate_addresses([a, b])
    assert [k.source_emergency_address_id for k in kept] == ["a-1"]
    assert [d.source_emergency_address_id for d in duplicates] == ["a-2"]


def test_filter_duplicate_addresses_keeps_blank_addresses_separately():
    """All-blank physical fields (e.g., caller-id endpoints whose
    'address' is the phone number itself) must NOT collapse into a
    single 'blank' bucket — each is its own logical record."""
    caller_id_1 = PreflightAddress(source_emergency_address_id="8336986471")
    caller_id_2 = PreflightAddress(source_emergency_address_id="9999999999")
    kept, duplicates = filter_duplicate_addresses([caller_id_1, caller_id_2])
    assert sorted(a.source_emergency_address_id for a in kept) == ["8336986471", "9999999999"]
    assert duplicates == []


async def test_write_address_treats_409_post_as_skipped_exists(db_session):
    """Live-surfaced on Atlantech myvoip 2026-05-26: the GET /addresses
    listing only surfaces rows from the portal's Emergency Addresses
    tab — it excludes Emergency Endpoints. When the writer re-runs for
    a caller-ID endpoint that already exists, the read-first match
    misses (the GET returns [] or just the regular addresses) and the
    POST 409s. Catch it and treat as skipped_exists, same defensive
    pattern as the createuser 404-on-success quirk."""
    from app.engine.netsapiens.errors import NetSapiensError

    tid, run_id = await _seed_run(db_session, slug=f"s4a409-{uuid4().hex[:6]}")
    addr = PreflightAddress(
        source_emergency_address_id="8336986471",
        source_user_id="address_endpoint",
    )

    class _Conflict409Client:
        def __init__(self):
            self.calls: list[tuple[str, str]] = []

        async def _request_json(self, method, path, *, params=None, json_body=None):
            self.calls.append((method, path))
            if method == "GET":
                return []  # listing doesn't surface the row (the bug)
            if method == "POST":
                raise NetSapiensError(f"POST {path} returned 409", status_code=409)
            return {}

    client = _Conflict409Client()
    dest_id, action = await write_address(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        dest_domain=_DEST,
        address=addr,
        destination_client=client,
    )
    assert action == "skipped_exists"
    assert dest_id == "8336986471"
    assert await get_destination_id(db_session, run_id, "address", "8336986471") == "8336986471"


async def test_write_address_passes_user_for_caller_id_endpoint(db_session):
    """Live-surfaced on Atlantech myvoip 2026-05-26: the caller-ID
    emergency endpoint (``user="address_endpoint"`` on the source) was
    created on the destination but landed under Inventory → Emergency
    Addresses instead of Emergency Endpoints, because the writer
    omitted the ``user`` field. Fix: pass ``user=source_user_id`` so
    the destination correctly classifies caller-ID endpoints (and
    domain-default ``*`` + per-user override variants)."""
    tid, run_id = await _seed_run(db_session, slug=f"s4ae-{uuid4().hex[:6]}")
    addr = PreflightAddress(
        source_emergency_address_id="8336986471",
        source_user_id="address_endpoint",
        address_name="address_endpoint",
    )
    captured_body: dict | None = None

    class _CaptureClient(_FakeClient):
        async def _request_json(self, method, path, *, params=None, json_body=None):
            nonlocal captured_body
            if method == "POST":
                captured_body = json_body
            return await super()._request_json(method, path, params=params, json_body=json_body)

    client = _CaptureClient()
    await write_address(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        dest_domain=_DEST,
        address=addr,
        destination_client=client,
    )
    assert captured_body is not None
    assert captured_body["user"] == "address_endpoint"
    # Operator-verified format uses underscored ``address_id`` (not
    # the dashed ``emergency-address-id``).
    assert captured_body["address_id"] == "8336986471"


async def test_write_address_creates(db_session):
    tid, run_id = await _seed_run(db_session, slug=f"s4a-{uuid4().hex[:6]}")
    addr = PreflightAddress(
        source_emergency_address_id="a-1",
        address_name="ABC HQ",
        caller_name="ABC Refrigeration",
        address_line_1="1306 Riverview Dr",
        address_city="Walnutport",
        address_state_province_abbreviation="PA",
        address_postal_code="18088",
        address_country_abbreviation="US",
        address_formatted_pidflo="<pidf/>",
    )
    client = _FakeClient()
    dest_id, action = await write_address(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        dest_domain=_DEST,
        address=addr,
        destination_client=client,
    )
    assert action == "created"
    assert dest_id == "a-1"
    # GET (idempotency read), POST (validate), POST (create),
    # GET (silent-fail verify).
    assert [m for m, _ in client.calls] == ["GET", "POST", "POST", "GET"]
    assert await get_destination_id(db_session, run_id, "address", "a-1") == "a-1"


async def test_write_time_frame_creates_days_of_week(db_session):
    tid, run_id = await _seed_run(db_session, slug=f"s4t-{uuid4().hex[:6]}")
    tf = PreflightTimeFrame(
        source_domain="abcrefrigeration.com",
        timeframe_name="Night",
        timeframe_type="days-of-week",
        raw_response={},
    )
    dow = PreflightTimeFrameDaysOfWeek(timeframe_recurrence_type="weekly", raw_response={})
    client = _FakeClient()
    dest_id, action = await write_time_frame(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        dest_domain=_DEST,
        time_frame=tf,
        dow_entries=[dow],
        destination_client=client,
    )
    assert action == "created"
    assert dest_id == "Night"
    assert await get_destination_id(db_session, run_id, "time_frame", "Night") == "Night"


async def test_write_dial_plan_skips_autocreated(db_session):
    tid, run_id = await _seed_run(db_session, slug=f"s4dp-{uuid4().hex[:6]}")
    client = _FakeClient()  # GET succeeds → the auto-created plan exists.
    dest_id, action = await write_dial_plan(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        source_domain="abcrefrigeration.com",
        dest_domain=_DEST,
        destination_client=client,
    )
    assert action == "skipped_exists"
    assert dest_id == _DEST
    got = await get_destination_id(db_session, run_id, "dial_plan", "abcrefrigeration.com")
    assert got == _DEST


async def test_write_dial_rule_creates(db_session):
    tid, run_id = await _seed_run(db_session, slug=f"s4dr-{uuid4().hex[:6]}")
    rule = PreflightDialRule(
        source_domain="abcrefrigeration.com",
        source_dialrule_id="dr-1",
        dial_rule_matching_to_uri="4000",
        dial_rule_translation_destination_user="4000",
        raw_response={},
    )
    client = _FakeClient()
    dest_id, action = await write_dial_rule(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        source_domain="abcrefrigeration.com",
        dest_domain=_DEST,
        dial_rule=rule,
        destination_client=client,
    )
    assert action == "created"
    assert dest_id == "4000"
    assert await get_destination_id(db_session, run_id, "dial_rule", "dr-1") == "4000"


def _capture_client_for_dial_rule():
    """Return ``(client, getter)`` where ``getter()`` retrieves the POST
    body the writer sent to the dialrules endpoint. Same pattern as the
    address-endpoint capture above."""
    captured: dict = {}

    class _CaptureClient(_FakeClient):
        async def _request_json(self, method, path, *, params=None, json_body=None):
            if method == "POST":
                captured["body"] = json_body
            return await super()._request_json(method, path, params=params, json_body=json_body)

    return _CaptureClient(), lambda: captured.get("body")


async def test_write_dial_rule_rewrites_destination_host(db_session):
    """A host field equal to the source domain is rewritten to the
    destination domain on the POST body. Spec NETSAPIENS_API_SPEC.md:
    1610 documents the requirement; this writer implements it."""
    tid, run_id = await _seed_run(db_session, slug=f"s4drh-{uuid4().hex[:6]}")
    rule = PreflightDialRule(
        source_domain="abcrefrigeration.com",
        source_dialrule_id="dr-host-1",
        dial_rule_matching_to_uri="4001",
        dial_rule_translation_destination_user="4001",
        dial_rule_translation_destination_host="abcrefrigeration.com",
        raw_response={},
    )
    client, get_body = _capture_client_for_dial_rule()
    await write_dial_rule(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        source_domain="abcrefrigeration.com",
        dest_domain=_DEST,
        dial_rule=rule,
        destination_client=client,
    )
    body = get_body()
    assert body is not None
    assert body["dial-rule-translation-destination-host"] == _DEST


async def test_write_dial_rule_passes_through_own_domain_macro(db_session):
    """``<OwnDomain>`` is NetSapiens-resolved at call time and must NOT
    be rewritten — it would point at the WRONG domain on the destination
    if we substituted at migration time."""
    tid, run_id = await _seed_run(db_session, slug=f"s4drm-{uuid4().hex[:6]}")
    rule = PreflightDialRule(
        source_domain="abcrefrigeration.com",
        source_dialrule_id="dr-macro-1",
        dial_rule_matching_to_uri="4002",
        dial_rule_translation_destination_user="4002",
        dial_rule_translation_destination_host="<OwnDomain>",
        raw_response={},
    )
    client, get_body = _capture_client_for_dial_rule()
    await write_dial_rule(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        source_domain="abcrefrigeration.com",
        dest_domain=_DEST,
        dial_rule=rule,
        destination_client=client,
    )
    body = get_body()
    assert body is not None
    assert body["dial-rule-translation-destination-host"] == "<OwnDomain>"


async def test_write_dial_rule_warns_on_cross_domain_host(db_session):
    """A literal host that doesn't reference the source domain is left
    unchanged and the writer surfaces a MANUAL ACTION warning naming
    the rule + the unmodified value, so the operator can confirm it's
    correct on the destination (it may be a deliberate cross-account
    reference)."""
    from app.services.migration._warnings import install_warning_collector

    tid, run_id = await _seed_run(db_session, slug=f"s4drx-{uuid4().hex[:6]}")
    rule = PreflightDialRule(
        source_domain="abcrefrigeration.com",
        source_dialrule_id="dr-cross-1",
        dial_rule_matching_to_uri="4003",
        dial_rule_translation_destination_user="4003",
        dial_rule_translation_destination_host="unrelated-account.com",
        raw_response={},
    )
    warnings: list[str] = []
    install_warning_collector(warnings)
    client, get_body = _capture_client_for_dial_rule()
    await write_dial_rule(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        source_domain="abcrefrigeration.com",
        dest_domain=_DEST,
        dial_rule=rule,
        destination_client=client,
    )
    # Host value unmodified in the POST body.
    body = get_body()
    assert body is not None
    assert body["dial-rule-translation-destination-host"] == "unrelated-account.com"
    # Warning surfaces naming the rule id + the unrecognized value.
    assert any(
        "dr-cross-1" in w and "unrelated-account.com" in w and "MANUAL ACTION" in w
        for w in warnings
    )


async def test_write_dial_rule_warns_on_stale_host_does_not_attempt_fix(db_session):
    """Operator-confirmed 2026-06-18 on 123medicaltransport: BOTH PUT
    and DELETE to ``/dialrules/{id}`` are silently no-op'd by
    Atlantech's reseller policy (PUT → 2xx, field unchanged; DELETE
    → 202, rule still listed). Rather than lie about a write the
    reseller policy will discard, the writer detects the drift and
    emits a MANUAL ACTION warning naming the wanted values, then
    records ``skipped_exists``. The supported recovery is to nuke
    the destination domain and re-migrate so the rule is POSTed
    fresh (POST to the collection still works)."""
    from app.services.migration._warnings import install_warning_collector

    tid, run_id = await _seed_run(db_session, slug=f"s4drp-{uuid4().hex[:6]}")
    rule = PreflightDialRule(
        source_domain="abcrefrigeration.com",
        source_dialrule_id="dr-patch-1",
        dial_rule_matching_to_uri="4099",
        dial_rule_translation_destination_user="4099",
        dial_rule_translation_destination_host="abcrefrigeration.com",
        raw_response={},
    )
    existing_rule = {
        "dialrule": "rule-existing-uuid",
        "dial-rule-matching-to-uri": "4099",
        "dial-rule-translation-destination-host": "abcrefrigeration.com",
    }

    class _DriftClient(_FakeClient):
        async def _request_json(self, method, path, *, params=None, json_body=None):
            self.calls.append((method, path))
            if method == "GET":
                return [existing_rule]
            return await super()._request_json(method, path, params=params, json_body=json_body)

    warnings: list[str] = []
    install_warning_collector(warnings)
    client = _DriftClient()
    dest_id, action = await write_dial_rule(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        source_domain="abcrefrigeration.com",
        dest_domain=_DEST,
        dial_rule=rule,
        destination_client=client,
    )
    assert action == "skipped_exists"
    assert dest_id == "4099"
    # GET only — no PUT, no DELETE, no POST. Both would silently
    # no-op under Atlantech's reseller policy, so we don't pretend.
    assert [m for m, _ in client.calls] == ["GET"]
    # Warning names the rule + the wanted destination-host so the
    # operator can fix in the portal or nuke+remigrate.
    assert any(
        "dr-patch-1" in w and "rule-existing-uuid" in w and _DEST in w and "MANUAL ACTION" in w
        for w in warnings
    )


async def test_write_dial_rule_skip_when_source_host_empty_existing_has_value(db_session):
    """Drift gate: when the source rule has NO host translation (None
    or empty) but the existing destination rule has one (e.g., a
    ``<OwnDomain>`` macro or an operator-customized literal), the
    writer must NOT PUT-update with an empty value — that would wipe
    the destination's pre-existing field. Behavior: record
    ``skipped_exists`` and leave the destination rule untouched."""
    tid, run_id = await _seed_run(db_session, slug=f"s4drs-{uuid4().hex[:6]}")
    rule = PreflightDialRule(
        source_domain="abcrefrigeration.com",
        source_dialrule_id="dr-empty-1",
        dial_rule_matching_to_uri="4098",
        dial_rule_translation_destination_user="4098",
        # Source has no destination-host or source-host translation.
        raw_response={},
    )
    existing_rule = {
        "dialrule": "rule-existing-keep-me",
        "dial-rule-matching-to-uri": "4098",
        # Existing destination rule has a macro that must NOT be wiped.
        "dial-rule-translation-destination-host": "<OwnDomain>",
    }

    captured: dict = {}

    class _PreserveClient(_FakeClient):
        async def _request_json(self, method, path, *, params=None, json_body=None):
            self.calls.append((method, path))
            if method == "GET":
                return [existing_rule]
            if method == "PUT":
                captured["body"] = json_body
                return {}
            return await super()._request_json(method, path, params=params, json_body=json_body)

    client = _PreserveClient()
    dest_id, action = await write_dial_rule(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        source_domain="abcrefrigeration.com",
        dest_domain=_DEST,
        dial_rule=rule,
        destination_client=client,
    )
    assert action == "skipped_exists"
    assert dest_id == "4098"
    # GET only — no PUT, because we wouldn't have anything meaningful to
    # send (and would have wiped the existing macro otherwise).
    assert [m for m, _ in client.calls] == ["GET"]
    assert "body" not in captured


async def test_write_user_creates(db_session):
    tid, run_id = await _seed_run(db_session, slug=f"s4u-{uuid4().hex[:6]}")
    user = PreflightUser(
        classify_variant="standard",
        is_destination_writable=True,
        source_domain="abcrefrigeration.com",
        source_user_ext="221",
        login_username="221@abcrefrigeration.com",
        name_first_name="Shawna",
        name_last_name="Driesbach",
        email="shawna@example.com",
        user_scope="Office Manager",
        raw_response={},
    )
    client = _FakeClient(get_raises=True, post_put_get_response={"account-status": "active"})
    dest_id, action = await write_user(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        dest_domain=_DEST,
        user=user,
        destination_client=client,
    )
    assert action == "created"
    assert dest_id == "221"
    # GET(404) → POST create → PUT pwd_hash → GET(verify account-status).
    assert [m for m, _ in client.calls] == ["GET", "POST", "PUT", "GET"]
    assert await get_destination_id(db_session, run_id, "user", "221") == "221"


async def test_write_user_sets_portal_password_after_create(db_session):
    tid, run_id = await _seed_run(db_session, slug=f"s4up-{uuid4().hex[:6]}")
    user = PreflightUser(
        classify_variant="standard",
        is_destination_writable=True,
        source_domain="abcrefrigeration.com",
        source_user_ext="221",
        login_username="221@abcrefrigeration.com",
        name_first_name="Shawna",
        name_last_name="Driesbach",
        email="shawna@example.com",
        user_scope="Office Manager",
        raw_response={},
    )
    client = _FakeClient(
        get_raises=True, post_put_get_response={"account-status": "active"}
    )  # user absent → create
    _dest_id, action = await write_user(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        dest_domain=_DEST,
        user=user,
        destination_client=client,
    )
    assert action == "created"
    # PUT runs after POST, carrying the default portal password,
    # then a verify-GET confirms account-status is not 'pwd reset'.
    assert [m for m, _ in client.calls] == ["GET", "POST", "PUT", "GET"]
    assert client.put_body == {"pwd_hash": "Welcome1"}


async def test_write_user_sets_portal_password_on_skipped_exists(db_session):
    tid, run_id = await _seed_run(db_session, slug=f"s4us-{uuid4().hex[:6]}")
    user = PreflightUser(
        classify_variant="standard",
        is_destination_writable=True,
        source_domain="abcrefrigeration.com",
        source_user_ext="221",
        login_username="221@abcrefrigeration.com",
        name_first_name="Shawna",
        name_last_name="Driesbach",
        email="shawna@example.com",
        user_scope="Office Manager",
        raw_response={},
    )
    # write_user discards the pre-PUT GET's return value (only the
    # absence of NetSapiensNotFound matters), so a list shape is fine
    # there; the post-PUT verify GET reads ``account-status`` and
    # needs the dict shape from post_put_get_response.
    client = _FakeClient(get_raises=False, post_put_get_response={"account-status": "active"})
    _dest_id, action = await write_user(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        dest_domain=_DEST,
        user=user,
        destination_client=client,
    )
    assert action == "skipped_exists"
    # PUT still runs on the skip path; verify-GET follows.
    assert [m for m, _ in client.calls] == ["GET", "PUT", "GET"]
    assert client.put_body == {"pwd_hash": "Welcome1"}


async def test_write_user_warns_when_password_put_silently_ignored(db_session, capsys):
    """Live-surfaced 2026-05-28 on myvoip.myvoip migration: the
    password PUT returned 2xx but the destination retained
    account-status='pwd reset' (the symptom that the user CANNOT log
    in with the default password). The writer must surface this loud
    via emit_warning so it lands in report.warnings — never silent."""
    from app.services.migration._warnings import install_warning_collector

    tid, run_id = await _seed_run(db_session, slug=f"s4uw-{uuid4().hex[:6]}")
    user = PreflightUser(
        classify_variant="standard",
        is_destination_writable=True,
        source_domain="abcrefrigeration.com",
        source_user_ext="221",
        login_username="221@abcrefrigeration.com",
        name_first_name="Shawna",
        name_last_name="Driesbach",
        email="shawna@example.com",
        user_scope="Office Manager",
        raw_response={},
    )
    warnings: list[str] = []
    install_warning_collector(warnings)
    # The post-PUT verify GET returns 'pwd reset' — the destination
    # silently ignored the password PUT.
    client = _FakeClient(get_raises=True, post_put_get_response={"account-status": "pwd reset"})
    _dest_id, action = await write_user(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        dest_domain=_DEST,
        user=user,
        destination_client=client,
    )
    assert action == "created"
    assert any("221" in w and "pwd reset" in w and "MANUAL ACTION" in w for w in warnings)


async def test_write_phone_number_creates(db_session):
    tid, run_id = await _seed_run(db_session, slug=f"s4p-{uuid4().hex[:6]}")
    phone = PreflightPhoneNumber(
        source_domain="abcrefrigeration.com",
        phonenumber="16107601711",
        raw_response={"dial-rule-translation-destination-user": "225"},
    )
    client = _FakeClient(get_raises=True)
    dest_id, action = await write_phone_number(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        dest_domain=_DEST,
        phone_number=phone,
        destination_client=client,
    )
    assert action == "created"
    assert dest_id == "16107601711"
    got = await get_destination_id(db_session, run_id, "phone_number", "16107601711")
    assert got == "16107601711"
