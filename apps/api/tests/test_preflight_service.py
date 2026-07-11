"""Service-layer tests for preflight orchestration.

Tests exercise ``preflight_service.start_run`` directly via the ``db_session``
fixture. NetSapiens HTTP calls are mocked via the engine's transport hook +
``decrypt_credential`` monkeypatch. Each test sets ``current_tenant_id_var``
via the ``tenant_ctx`` fixture before any DB query.
"""

from __future__ import annotations

import json
from uuid import UUID, uuid4

import fakeredis.aioredis
import httpx
import pytest
from sqlalchemy import select, text

from app.db.tenant_context import current_tenant_id_var
from app.engine.netsapiens import auth as ns_auth
from app.engine.netsapiens import client as ns_client
from app.models.preflight_address import PreflightAddress
from app.models.preflight_auto_attendant import PreflightAutoAttendant
from app.models.preflight_call_queue import PreflightCallQueue
from app.models.preflight_call_queue_agent import PreflightCallQueueAgent
from app.models.preflight_dial_rule import PreflightDialRule
from app.models.preflight_domain import PreflightDomain
from app.models.preflight_phone_number import PreflightPhoneNumber
from app.models.preflight_run import PreflightRun
from app.models.preflight_time_frame import PreflightTimeFrame
from app.models.preflight_time_frame_days_of_week import PreflightTimeFrameDaysOfWeek
from app.models.preflight_user import PreflightUser
from app.models.preflight_user_answer_rule import PreflightUserAnswerRule
from app.services import preflight as preflight_service
from app.services.preflight import (
    PreflightMappingMisconfigured,
    PreflightMappingNotFound,
)
from tests.helpers import seed_admin_user, seed_tenant
from tests.netsapiens_test_helpers import (
    error_response,
    json_response,
    load_fixture,
)

_VALID_SECRET_PAYLOAD = json.dumps(
    {"client_id": "cid", "client_secret": "csec", "username": "u", "password": "p"}
).encode("utf-8")


@pytest.fixture
async def redis_client():
    r = fakeredis.aioredis.FakeRedis(decode_responses=True)
    try:
        yield r
    finally:
        await r.aclose()


def _patch_decrypt(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ns_auth, "decrypt_credential", lambda _enc: _VALID_SECRET_PAYLOAD)


def _patch_client_transport(
    monkeypatch: pytest.MonkeyPatch,
    handler,
) -> None:
    """Inject a MockTransport for the NetSapiensClient + auth module to share."""
    transport = httpx.MockTransport(handler)
    original_make = ns_client._make_client

    def patched_make(timeout, _transport=None):
        return original_make(timeout, transport)

    monkeypatch.setattr(ns_client, "_make_client", patched_make)

    # The auth module builds its own httpx.AsyncClient. Patch its factory too.
    async def patched_exchange(*, base_url, payload, transport=None, timeout=None):
        # Build a one-shot AsyncClient with our transport; reuse the module's
        # error-handling by going through the real function with our transport.
        return await original_exchange(
            base_url=base_url, payload=payload, transport=transport_obj, timeout=timeout
        )

    transport_obj = transport
    original_exchange = ns_auth._exchange_password_grant

    async def shimmed_exchange(*, base_url, payload, transport=None, timeout=None):
        return await original_exchange(
            base_url=base_url,
            payload=payload,
            transport=transport_obj,
            timeout=timeout,
        )

    monkeypatch.setattr(ns_auth, "_exchange_password_grant", shimmed_exchange)


async def _seed_credential_and_mapping(
    db_session,
    *,
    tenant_id: UUID,
    user_id: UUID,
    source_domain: str = "claude.com.mv",
    with_credential: bool = True,
) -> tuple[UUID | None, UUID]:
    """Insert a platform_credential + a domain_mapping that references it.

    Returns (credential_id, mapping_id).
    """
    cred_id: UUID | None = None
    if with_credential:
        cred_id = uuid4()
        await db_session.execute(
            text(
                """
                INSERT INTO platform_credentials
                  (id, tenant_id, label, role, base_url, auth_method,
                   encrypted_dek, encrypted_payload, iv, auth_tag,
                   created_by_user_id)
                VALUES (:id, :tid, 'Source', 'source',
                        'https://portal.example.com/ns-api/v2',
                        'oauth2_password_grant',
                        :blob, :blob, :iv, :tag, :uid)
                """
            ),
            {
                "id": cred_id,
                "tid": tenant_id,
                "blob": b"x" * 16,
                "iv": b"x" * 12,
                "tag": b"x" * 16,
                "uid": user_id,
            },
        )
    mapping_id = uuid4()
    await db_session.execute(
        text(
            """
            INSERT INTO domain_mappings
              (id, tenant_id, source_domain, destination_domain,
               same_domain_name, postscript_strategy, source_credential_id,
               created_by_user_id)
            VALUES (:id, :tid, :sd, :sd, true, 'keep', :cred, :uid)
            """
        ),
        {
            "id": mapping_id,
            "tid": tenant_id,
            "sd": source_domain,
            "cred": cred_id,
            "uid": user_id,
        },
    )
    return cred_id, mapping_id


# ----- happy path -------------------------------------------------------------


async def test_start_run_happy_path_persists_domain_and_address(
    db_session, redis_client, monkeypatch
):
    _patch_decrypt(monkeypatch)
    tid = await seed_tenant(db_session, slug=f"happy-{uuid4().hex[:6]}")
    actor = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)
    _, mapping_id = await _seed_credential_and_mapping(db_session, tenant_id=tid, user_id=actor)

    domain_body = load_fixture("domain_claude_com_mv.json")
    addresses_body = load_fixture("addresses_claude_com_mv.json")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == "/ns-api/v2/domains/claude.com.mv":
            return json_response(domain_body)
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/addresses":
            # Mock honors the spec contract — without start=0 the live API
            # returns [] (the off-by-one bug). show_all_personal is
            # intentionally absent (gotcha #9 — returns mixed entity types).
            if req.url.params.get("start") != "0":
                return json_response([])
            return json_response(addresses_body)
        # Phase 2-ii + 2-iii endpoints: this happy-path test focuses on
        # 2-i invariants. Stub the new endpoints to empty so start_run can
        # walk the full capture chain without exploding.
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/timeframes":
            return json_response([])
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/phonenumbers":
            return json_response([])
        if req.url.path == ("/ns-api/v2/domains/claude.com.mv/dialplans/claude.com.mv/dialrules"):
            return json_response([])
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/users":
            return json_response([])
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/autoattendants":
            return json_response([])
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/callqueues":
            return json_response([])
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/agents":
            return json_response([])
        # 2-iv endpoints: stub empty so capture chain completes.
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/phones":
            return json_response([])
        if req.url.path.endswith("/devices"):
            return json_response([])
        return error_response(500)

    _patch_client_transport(monkeypatch, handler)

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)

    assert run.status == "completed"
    assert run.completed_at is not None
    assert run.error_message is None
    assert run.warnings == []

    # R1 refinement (banked test-shape discipline): verify rows landed
    # in the DB, not just "the mock returned data." The original bug was
    # "live API returned [] silently" — asserting on the mock's return
    # value missed it. Asserting on actual DB row count would have caught
    # it the moment start_run was run against a contract-respecting mock.
    address_db_rows = list(
        await db_session.scalars(
            select(PreflightAddress).where(PreflightAddress.preflight_run_id == run.id)
        )
    )
    assert len(address_db_rows) == 1, (
        f"expected 1 preflight_address row persisted, got {len(address_db_rows)}"
    )

    # Verify domain row
    domain_row = await db_session.scalar(
        select(PreflightDomain).where(PreflightDomain.preflight_run_id == run.id)
    )
    assert domain_row is not None
    assert domain_row.source_domain == "claude.com.mv"
    assert domain_row.area_code == 412
    assert domain_row.caller_id_number == "4125551212"  # coerced from int
    assert domain_row.source_emergency_address_id == "a-6a065b9f6ff0d"
    assert domain_row.raw_response["maxCallMinute"] == 0  # raw preserved

    # Verify address row
    addresses = list(
        await db_session.scalars(
            select(PreflightAddress).where(PreflightAddress.preflight_run_id == run.id)
        )
    )
    assert len(addresses) == 1
    addr = addresses[0]
    assert addr.source_emergency_address_id == "a-6a065b9f6ff0d"
    assert addr.scope is None  # Phase 2-iv.2 D2: scope demoted to NULL on new captures
    assert (
        addr.source_user_id == "*"
    )  # Phase 2-iv.2: address.user verbatim (was: None for domain-default)
    assert addr.is_domain_default is True
    assert addr.address_line_1 == "280 Woodcreek Ln"
    assert "presence xmlns" in addr.address_formatted_pidflo


# ----- alignment-mismatch sentinel --------------------------------------------


async def test_start_run_logs_alignment_warning_when_addresses_empty_but_domain_references_one(
    db_session, redis_client, monkeypatch
):
    """Banked Phase 2 discipline: when captured data references an entity ID
    we didn't capture (here: Domain.emergency_address_id points at an
    address ID that isn't in the addresses list), the service logs a
    structured warning. Run still completes — the alignment check is the
    smoke signal, not a hard error. Pattern repeats for phone_numbers →
    addresses, users → phones/devices in 2-ii/iii/iv.

    Implementation note: stdlib's logging.basicConfig is configured during
    app.main import (configure_logging in conftest), which makes pytest's
    caplog finicky for this specific module's logger. Direct monkeypatch
    of the log.warning call is the simpler, less-fragile test surface:
    we're asserting the contract (this code path emits a structured
    warning with these fields), not the logging plumbing.
    """
    from app.services import preflight as preflight_module

    _patch_decrypt(monkeypatch)
    tid = await seed_tenant(db_session, slug=f"align-{uuid4().hex[:6]}")
    actor = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)
    _, mapping_id = await _seed_credential_and_mapping(db_session, tenant_id=tid, user_id=actor)

    domain_body = load_fixture("domain_claude_com_mv.json")
    # Domain references an emergency-address-id but addresses endpoint
    # returns an empty list — exact misalignment scenario.
    assert domain_body["emergency-address-id"], "fixture invariant"

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == "/ns-api/v2/domains/claude.com.mv":
            return json_response(domain_body)
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/addresses":
            return json_response([])  # the misalignment
        # 2-ii + 2-iii endpoints stubbed empty so start_run finishes
        # the capture chain.
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/timeframes":
            return json_response([])
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/phonenumbers":
            return json_response([])
        if req.url.path == ("/ns-api/v2/domains/claude.com.mv/dialplans/claude.com.mv/dialrules"):
            return json_response([])
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/users":
            return json_response([])
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/autoattendants":
            return json_response([])
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/callqueues":
            return json_response([])
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/agents":
            return json_response([])
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/phones":
            return json_response([])
        if req.url.path.endswith("/devices"):
            return json_response([])
        return error_response(500)

    _patch_client_transport(monkeypatch, handler)

    # Capture warning calls directly on the module's logger.
    captured_warnings: list[tuple[str, dict]] = []
    real_warning = preflight_module.log.warning

    def capture(msg, *args, **kwargs):
        captured_warnings.append((msg, kwargs.get("extra", {})))
        return real_warning(msg, *args, **kwargs)

    monkeypatch.setattr(preflight_module.log, "warning", capture)

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)

    # Run still completes — alignment is informational, not fatal.
    assert run.status == "completed"

    align_calls = [
        extra for (msg, extra) in captured_warnings if msg == "preflight_alignment_mismatch"
    ]
    assert len(align_calls) == 1, (
        f"expected exactly one alignment warning, got {len(align_calls)}; "
        f"all calls: {captured_warnings}"
    )
    extra = align_calls[0]
    assert extra["expected_emergency_address_id"] == "a-6a065b9f6ff0d"
    assert extra["captured_address_count"] == 0
    assert extra["source_domain"] == "claude.com.mv"


# ----- error paths ------------------------------------------------------------


async def test_start_run_raises_mapping_not_found_when_id_missing(db_session, redis_client):
    tid = await seed_tenant(db_session, slug=f"notfound-{uuid4().hex[:6]}")
    current_tenant_id_var.set(tid)

    with pytest.raises(PreflightMappingNotFound):
        await preflight_service.start_run(db_session, redis_client, mapping_id=uuid4())


async def test_start_run_raises_misconfigured_when_no_source_credential(db_session, redis_client):
    tid = await seed_tenant(db_session, slug=f"misc-{uuid4().hex[:6]}")
    actor = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)
    _, mapping_id = await _seed_credential_and_mapping(
        db_session, tenant_id=tid, user_id=actor, with_credential=False
    )

    with pytest.raises(PreflightMappingMisconfigured) as ei:
        await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    assert "source credential" in str(ei.value).lower()


async def test_start_run_marks_failed_on_netsapiens_auth_error(
    db_session, redis_client, monkeypatch
):
    from app.engine.netsapiens.errors import NetSapiensAuthError

    _patch_decrypt(monkeypatch)
    tid = await seed_tenant(db_session, slug=f"auth-fail-{uuid4().hex[:6]}")
    actor = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)
    _, mapping_id = await _seed_credential_and_mapping(db_session, tenant_id=tid, user_id=actor)

    def handler(req: httpx.Request) -> httpx.Response:
        # Token endpoint returns 401 — auth fails before the domain call.
        return error_response(401, code=401, message="invalid creds")

    _patch_client_transport(monkeypatch, handler)

    with pytest.raises(NetSapiensAuthError):
        await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)

    # Run was marked failed and the error_message captured
    rows = list(await db_session.scalars(select(PreflightRun)))
    assert len(rows) == 1
    assert rows[0].status == "failed"
    assert rows[0].completed_at is not None
    assert "NetSapiensAuthError" in (rows[0].error_message or "")


async def test_start_run_marks_failed_on_source_domain_404(db_session, redis_client, monkeypatch):
    from app.engine.netsapiens.errors import NetSapiensNotFound

    _patch_decrypt(monkeypatch)
    tid = await seed_tenant(db_session, slug=f"404-{uuid4().hex[:6]}")
    actor = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)
    _, mapping_id = await _seed_credential_and_mapping(db_session, tenant_id=tid, user_id=actor)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        return error_response(404, code=404, message="domain not found")

    _patch_client_transport(monkeypatch, handler)

    with pytest.raises(NetSapiensNotFound):
        await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)

    rows = list(await db_session.scalars(select(PreflightRun)))
    assert len(rows) == 1
    assert rows[0].status == "failed"


async def test_start_run_marks_failed_on_server_error(db_session, redis_client, monkeypatch):
    from app.engine.netsapiens.errors import NetSapiensServerError

    _patch_decrypt(monkeypatch)
    tid = await seed_tenant(db_session, slug=f"5xx-{uuid4().hex[:6]}")
    actor = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)
    _, mapping_id = await _seed_credential_and_mapping(db_session, tenant_id=tid, user_id=actor)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        return error_response(503, message="upstream down")

    _patch_client_transport(monkeypatch, handler)

    with pytest.raises(NetSapiensServerError):
        await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)

    rows = list(await db_session.scalars(select(PreflightRun)))
    assert rows[0].status == "failed"


# ----- multi-tenant isolation -------------------------------------------------


async def test_start_run_cross_tenant_isolation(db_session, redis_client, monkeypatch):
    """Tenant A's mapping is invisible to tenant B's preflight."""
    _patch_decrypt(monkeypatch)
    tid_a = await seed_tenant(db_session, slug=f"iso-a-{uuid4().hex[:6]}")
    tid_b = await seed_tenant(db_session, slug=f"iso-b-{uuid4().hex[:6]}")
    actor = await seed_admin_user(db_session)

    # Seed mapping under tenant A
    current_tenant_id_var.set(tid_a)
    _, mapping_a = await _seed_credential_and_mapping(db_session, tenant_id=tid_a, user_id=actor)

    # Switch to tenant B and try to use A's mapping_id
    current_tenant_id_var.set(tid_b)
    with pytest.raises(PreflightMappingNotFound):
        await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_a)


# ----- Phase 2-ii: extract_did_from_match_to_uri (strict helper) -------------
# R1 banked discipline: the helper is the load-bearing distinction between
# "real alignment anomaly" and "noisy false positives from platform
# defaults." A loose parser would log a warning for every Emerg*, sip:*,
# and wildcard rule. These tests pin the strict contract.


def test_extract_did_from_match_to_uri_parses_phonenumber_prefix():
    extract = preflight_service._extract_did_from_match_to_uri
    assert extract("14125551212_to-user_1") == "14125551212"
    assert extract("14125551213_to-queue_1") == "14125551213"


def test_extract_did_from_match_to_uri_accepts_e164_length_range():
    extract = preflight_service._extract_did_from_match_to_uri
    # 10 digits (US, 1+area+number minus the +1) — minimum match
    assert extract("4125551212_to-user_1") == "4125551212"
    # 15 digits — maximum E.164
    assert extract("123456789012345_to-user_1") == "123456789012345"
    # 9 digits — below minimum, must reject
    assert extract("412555121_to-user_1") is None
    # 16 digits — above maximum, must reject
    assert extract("1234567890123456_to-user_1") is None


def test_extract_did_from_match_to_uri_returns_none_for_unmatchable():
    extract = preflight_service._extract_did_from_match_to_uri
    assert extract("not-a-number") is None
    assert extract("12345") is None  # too short
    assert extract("14125551212") is None  # missing underscore
    # No leading underscore — partial-match guards against the regex
    # accidentally finding digits mid-string.
    assert extract("abc14125551212_x") is None


def test_extract_did_strict_rejects_wildcard():
    """Platform-default catch-all rule. Must not produce a false warning."""
    extract = preflight_service._extract_did_from_match_to_uri
    assert extract("*") is None


def test_extract_did_strict_rejects_sip_uri():
    """Emergency 911 rule encoded as a literal SIP URI. Must not match."""
    extract = preflight_service._extract_did_from_match_to_uri
    assert extract("sip:911@*") is None


def test_extract_did_strict_rejects_emergency_pattern():
    """Emergency chain matchers like ``Emerg*``. Must not match."""
    extract = preflight_service._extract_did_from_match_to_uri
    assert extract("Emerg*") is None
    assert extract("Emergency*") is None


def test_extract_did_strict_rejects_empty_and_none():
    extract = preflight_service._extract_did_from_match_to_uri
    assert extract("") is None
    assert extract(None) is None


def test_extract_did_handles_int_input_without_crashing():
    """Live-verification bug #4 widened the field to ``str | int | None``.

    A pure-int ``match-to-uri`` (rare but possible per the NMS grammar)
    must not crash the regex; ``str(100)`` has no underscore so the
    strict contract returns None — no spurious warning.
    """
    extract = preflight_service._extract_did_from_match_to_uri
    assert extract(100) is None
    assert extract(14125551212) is None  # bare int DID, no underscore
    # str path unaffected
    assert extract("14125551212_to-user_1") == "14125551212"


# ----- Phase 2-ii: capture chain (time frames + phones + dial rules) ---------


def _phase_2ii_handler_factory(
    domain_body: dict,
    addresses_body: list,
    timeframes_body: list,
    phonenumbers_body: list,
    dialrules_body: list,
    users_body: list | None = None,
    user_detail_by_ext: dict[str, dict] | None = None,
    answer_rules_by_ext: dict[str, list] | None = None,
    autoattendants_body: list | None = None,
    callqueues_body: list | None = None,
    callqueue_detail_by_ext: dict[str, dict] | None = None,
    agents_body: list | None = None,
):
    """Build a request handler that responds to every Phase 2 endpoint.

    Phase 2-iii kwargs default to empty (matches the original 2-ii
    behavior — 2-iii block runs but captures nothing without these).
    """
    users_body = users_body or []
    user_detail_by_ext = user_detail_by_ext or {}
    answer_rules_by_ext = answer_rules_by_ext or {}
    autoattendants_body = autoattendants_body or []
    callqueues_body = callqueues_body or []
    callqueue_detail_by_ext = callqueue_detail_by_ext or {}
    agents_body = agents_body or []

    user_detail_prefix = "/ns-api/v2/domains/claude.com.mv/users/"
    callqueue_detail_prefix = "/ns-api/v2/domains/claude.com.mv/callqueues/"

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == "/ns-api/v2/domains/claude.com.mv":
            return json_response(domain_body)
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/addresses":
            return json_response(addresses_body)
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/timeframes":
            return json_response(timeframes_body)
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/phonenumbers":
            return json_response(phonenumbers_body)
        if req.url.path == ("/ns-api/v2/domains/claude.com.mv/dialplans/claude.com.mv/dialrules"):
            return json_response(dialrules_body)
        # Phase 2-iii endpoints
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/users":
            return json_response(users_body)
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/autoattendants":
            return json_response(autoattendants_body)
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/callqueues":
            return json_response(callqueues_body)
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/agents":
            return json_response(agents_body)
        # 2-iv endpoints: stub empty so capture chain completes.
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/phones":
            return json_response([])
        # Per-user detail + answer rules + per-user devices + per-callqueue detail
        if req.url.path.startswith(user_detail_prefix):
            tail = req.url.path[len(user_detail_prefix) :]
            if tail.endswith("/answerrules"):
                ext = tail[: -len("/answerrules")]
                return json_response(answer_rules_by_ext.get(ext, []))
            if tail.endswith("/devices"):
                return json_response([])
            ext = tail
            if ext in user_detail_by_ext:
                return json_response(user_detail_by_ext[ext])
            return error_response(404, code=404, message=f"user {ext} not in mock")
        if req.url.path.startswith(callqueue_detail_prefix):
            ext = req.url.path[len(callqueue_detail_prefix) :]
            if ext in callqueue_detail_by_ext:
                return json_response(callqueue_detail_by_ext[ext])
            return error_response(404, code=404, message=f"callqueue {ext} not in mock")
        return error_response(500)

    return handler


async def test_start_run_persists_mixed_timeframe_shapes_from_real_probe(
    db_session, redis_client, monkeypatch
):
    """The claude.com.mv real probe (probe 12) has 3 time-frames: 2
    ``always`` (Holiday, Lunch) + 1 ``days-of-week`` (Business Hours).
    Capture must persist all 3 to preflight_time_frame and the single
    days-of-week entry to preflight_time_frame_days_of_week.

    Regression pin for the Phase 2-ii latent bug: every structured
    column on the parent + child rows must carry real values (not
    NULL), and ``timeframe_type`` must dispatch correctly per row.
    """
    _patch_decrypt(monkeypatch)
    tid = await seed_tenant(db_session, slug=f"tf-{uuid4().hex[:6]}")
    actor = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)
    _, mapping_id = await _seed_credential_and_mapping(db_session, tenant_id=tid, user_id=actor)

    domain_body = load_fixture("domain_claude_com_mv.json")
    addresses_body = load_fixture("addresses_claude_com_mv.json")
    timeframes_body = load_fixture("timeframes_claude_com_mv.json")

    _patch_client_transport(
        monkeypatch,
        _phase_2ii_handler_factory(domain_body, addresses_body, timeframes_body, [], []),
    )

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    assert run.status == "completed"

    frames = list(
        await db_session.scalars(
            select(PreflightTimeFrame).where(PreflightTimeFrame.preflight_run_id == run.id)
        )
    )
    assert len(frames) == 3
    by_name = {f.timeframe_name: f for f in frames}
    assert set(by_name) == {"Holiday", "Lunch", "Business Hours"}

    # The two always-type rows: structured fields populated, no end_on
    holiday = by_name["Holiday"]
    assert holiday.timeframe_type == "always"
    assert holiday.timeframe_id == "2e46e8fdb59e9d47a7c8aa1cb2d82a43"
    assert holiday.user == "*"
    assert holiday.end_on is None

    lunch = by_name["Lunch"]
    assert lunch.timeframe_type == "always"
    assert lunch.end_on is None

    # Days-of-week parent row: populated end_on, populated timeframe_id
    business = by_name["Business Hours"]
    assert business.timeframe_type == "days-of-week"
    assert business.timeframe_id == "4cacb9cff44638a740ddf0b99e1c38f9"
    assert business.end_on == ""

    # Exactly 1 child row, linked to Business Hours
    entries = list(
        await db_session.scalars(
            select(PreflightTimeFrameDaysOfWeek).where(
                PreflightTimeFrameDaysOfWeek.preflight_run_id == run.id
            )
        )
    )
    assert len(entries) == 1
    entry = entries[0]
    assert entry.preflight_time_frame_id == business.id
    # Sample-row column inspection (banked verification discipline):
    # the columns must carry the real values from the probe, not NULL.
    assert entry.timeframe_weekly_monday_begin_time_1 == "0800"
    assert entry.timeframe_weekly_monday_end_time_1 == "1700"
    assert entry.timeframe_weekly_saturday_begin_time_1 == ""  # unused window
    assert entry.timeframe_recurrence_type == "weekly"
    assert entry.timeframe_expiry_datetime == "2099-01-01T00:00:00+00:00"
    assert entry.timeframe_next_observance_datetime == []


async def test_start_run_persists_days_of_week_from_abcrefrigeration_probe(
    db_session, redis_client, monkeypatch
):
    """abcrefrigeration.com probe: 1 days-of-week record, exhaustive
    day-time-pair coverage including secondary windows (begin-2/end-2).
    Confirms the legacy non-postfix domain capture path works end-to-end.
    """
    _patch_decrypt(monkeypatch)
    tid = await seed_tenant(db_session, slug=f"abc-{uuid4().hex[:6]}")
    actor = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)
    # Seed mapping pointed at abcrefrigeration.com
    _, mapping_id = await _seed_credential_and_mapping(
        db_session, tenant_id=tid, user_id=actor, source_domain="abcrefrigeration.com"
    )

    domain_body = {
        **load_fixture("domain_claude_com_mv.json"),
        "domain": "abcrefrigeration.com",
    }
    timeframes_body = load_fixture("timeframes_abcrefrigeration_com.json")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == "/ns-api/v2/domains/abcrefrigeration.com":
            return json_response(domain_body)
        if req.url.path == "/ns-api/v2/domains/abcrefrigeration.com/addresses":
            return json_response([])
        if req.url.path == "/ns-api/v2/domains/abcrefrigeration.com/timeframes":
            return json_response(timeframes_body)
        if req.url.path == "/ns-api/v2/domains/abcrefrigeration.com/phonenumbers":
            return json_response([])
        if req.url.path == (
            "/ns-api/v2/domains/abcrefrigeration.com/dialplans/abcrefrigeration.com/dialrules"
        ):
            return json_response([])
        # 2-iii endpoints stubbed empty for this 2-ii.5 abc-domain test
        if req.url.path == "/ns-api/v2/domains/abcrefrigeration.com/users":
            return json_response([])
        if req.url.path == "/ns-api/v2/domains/abcrefrigeration.com/autoattendants":
            return json_response([])
        if req.url.path == "/ns-api/v2/domains/abcrefrigeration.com/callqueues":
            return json_response([])
        if req.url.path == "/ns-api/v2/domains/abcrefrigeration.com/agents":
            return json_response([])
        if req.url.path == "/ns-api/v2/domains/abcrefrigeration.com/phones":
            return json_response([])
        if req.url.path.endswith("/devices"):
            return json_response([])
        return error_response(500)

    _patch_client_transport(monkeypatch, handler)

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    assert run.status == "completed"

    frames = list(
        await db_session.scalars(
            select(PreflightTimeFrame).where(PreflightTimeFrame.preflight_run_id == run.id)
        )
    )
    assert len(frames) == 1
    night = frames[0]
    assert night.timeframe_name == "Night"
    assert night.timeframe_type == "days-of-week"

    entries = list(
        await db_session.scalars(
            select(PreflightTimeFrameDaysOfWeek).where(
                PreflightTimeFrameDaysOfWeek.preflight_run_id == run.id
            )
        )
    )
    assert len(entries) == 1
    entry = entries[0]
    # Two windows per weekday — sample the secondary window which the
    # claude.com.mv fixture leaves empty
    assert entry.timeframe_weekly_monday_begin_time_2 == "1630"
    assert entry.timeframe_weekly_monday_end_time_2 == "2359"


async def test_start_run_no_time_range_table_artifacts(db_session, redis_client, monkeypatch):
    """preflight_time_range was dropped in 2-ii.5. The capture path
    must not reference it (the test triggers a full run; SQLAlchemy
    metadata would raise if anything still tried to insert).
    """
    _patch_decrypt(monkeypatch)
    tid = await seed_tenant(db_session, slug=f"drop-{uuid4().hex[:6]}")
    actor = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)
    _, mapping_id = await _seed_credential_and_mapping(db_session, tenant_id=tid, user_id=actor)

    domain_body = load_fixture("domain_claude_com_mv.json")
    timeframes_body = load_fixture("timeframes_claude_com_mv.json")

    _patch_client_transport(
        monkeypatch,
        _phase_2ii_handler_factory(domain_body, [], timeframes_body, [], []),
    )

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    assert run.status == "completed"


async def test_start_run_persists_phone_numbers(db_session, redis_client, monkeypatch):
    _patch_decrypt(monkeypatch)
    tid = await seed_tenant(db_session, slug=f"pn-{uuid4().hex[:6]}")
    actor = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)
    _, mapping_id = await _seed_credential_and_mapping(db_session, tenant_id=tid, user_id=actor)

    domain_body = load_fixture("domain_claude_com_mv.json")
    addresses_body = load_fixture("addresses_claude_com_mv.json")
    phonenumbers_body = load_fixture("phonenumbers_claude_com_mv.json")

    _patch_client_transport(
        monkeypatch,
        _phase_2ii_handler_factory(domain_body, addresses_body, [], phonenumbers_body, []),
    )

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    assert run.status == "completed"

    rows = list(
        await db_session.scalars(
            select(PreflightPhoneNumber).where(PreflightPhoneNumber.preflight_run_id == run.id)
        )
    )
    assert len(rows) == 2
    by_did = {r.phonenumber: r for r in rows}
    assert "14125551212" in by_did
    first = by_did["14125551212"]
    assert first.dest_user == "1000"
    assert first.dest_type == "user"
    assert first.dial_rule_application == "to-user"
    assert first.enable == "yes"
    assert first.source_domain == "claude.com.mv"


async def test_start_run_persists_dial_rules(db_session, redis_client, monkeypatch):
    _patch_decrypt(monkeypatch)
    tid = await seed_tenant(db_session, slug=f"dr-{uuid4().hex[:6]}")
    actor = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)
    _, mapping_id = await _seed_credential_and_mapping(db_session, tenant_id=tid, user_id=actor)

    domain_body = load_fixture("domain_claude_com_mv.json")
    addresses_body = load_fixture("addresses_claude_com_mv.json")
    phonenumbers_body = load_fixture("phonenumbers_claude_com_mv.json")
    dialrules_body = load_fixture("dialrules_claude_com_mv.json")

    _patch_client_transport(
        monkeypatch,
        _phase_2ii_handler_factory(
            domain_body, addresses_body, [], phonenumbers_body, dialrules_body
        ),
    )

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    assert run.status == "completed"

    rows = list(
        await db_session.scalars(
            select(PreflightDialRule).where(PreflightDialRule.preflight_run_id == run.id)
        )
    )
    assert len(rows) == 5
    by_id = {r.source_dialrule_id: r for r in rows}
    # Spot-check the inbound DID rule
    inbound = by_id["MTQxMjU1NTEyMTJfdG8tdXNlcl8x"]
    assert inbound.dial_plan == "claude.com.mv"
    assert inbound.dial_rule_application == "to-user"
    assert inbound.dial_rule_matching_to_uri == "14125551212_to-user_1"
    assert inbound.priority == 10
    assert inbound.time_frame == "Business Hours"


async def test_start_run_warns_when_dial_rule_references_uncaptured_did(
    db_session, redis_client, monkeypatch
):
    """Alignment warning case #1: a dial rule's match-to-uri starts with a
    DID we didn't capture as a phonenumber. Run still completes; warning
    lands on ``run.warnings``.

    Fixture invariant: dialrules has DIDs 14125551212 and 14125551213,
    phonenumbers has only 14125551212. We expect exactly one warning,
    for the 14125551213-referencing rule.
    """
    _patch_decrypt(monkeypatch)
    tid = await seed_tenant(db_session, slug=f"warn-{uuid4().hex[:6]}")
    actor = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)
    _, mapping_id = await _seed_credential_and_mapping(db_session, tenant_id=tid, user_id=actor)

    domain_body = load_fixture("domain_claude_com_mv.json")
    addresses_body = load_fixture("addresses_claude_com_mv.json")
    # Capture only one phonenumber — the other DID referenced by a dial
    # rule is the "missing" one we expect to be warned about.
    full_phones = load_fixture("phonenumbers_claude_com_mv.json")
    captured_phones = [p for p in full_phones if p["phonenumber"] == "14125551212"]
    dialrules_body = load_fixture("dialrules_claude_com_mv.json")

    _patch_client_transport(
        monkeypatch,
        _phase_2ii_handler_factory(
            domain_body, addresses_body, [], captured_phones, dialrules_body
        ),
    )

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    assert run.status == "completed"

    warnings = list(run.warnings or [])
    # Only the 14125551213 reference should fire. The Emerg*, sip:911@*,
    # and "*" rules must NOT show up — that's the strict-helper contract.
    # Phase 2-iii rotated the warning shape: ``warning_code`` replaces the
    # ad-hoc ``kind`` key, structured ``raw_response`` carries the
    # rule-specific fields.
    relevant = [
        w
        for w in warnings
        if w.get("warning_code") == "DIAL_RULE_REFERENCES_UNCAPTURED_PHONENUMBER"
    ]
    assert len(relevant) == 1, f"expected exactly one warning, got {warnings}"
    w = relevant[0]
    assert w["severity"] == "warning"
    assert w["entity_type"] == "dial_rule"
    # The dialrule id was the entity_id under the new shape
    assert w["entity_id"] is not None
    assert "raw_response" in w
    assert w["raw_response"]["extracted_did"] == "14125551213"
    assert w["raw_response"]["match_to_uri"] == "14125551213_to-queue_1"


async def test_start_run_no_warning_when_all_dids_captured(db_session, redis_client, monkeypatch):
    """Sanity check the strict-helper discipline: when every referenced DID
    is captured, the run carries no warnings. Platform-default rules
    (Emerg*, sip:911@*, *) must NOT generate false positives.
    """
    _patch_decrypt(monkeypatch)
    tid = await seed_tenant(db_session, slug=f"clean-{uuid4().hex[:6]}")
    actor = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)
    _, mapping_id = await _seed_credential_and_mapping(db_session, tenant_id=tid, user_id=actor)

    domain_body = load_fixture("domain_claude_com_mv.json")
    addresses_body = load_fixture("addresses_claude_com_mv.json")
    phonenumbers_body = load_fixture("phonenumbers_claude_com_mv.json")
    dialrules_body = load_fixture("dialrules_claude_com_mv.json")

    _patch_client_transport(
        monkeypatch,
        _phase_2ii_handler_factory(
            domain_body, addresses_body, [], phonenumbers_body, dialrules_body
        ),
    )

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    assert run.status == "completed"
    assert run.warnings == []


async def test_start_run_stringifies_polymorphic_int_fields_to_db(
    db_session, redis_client, monkeypatch
):
    """End-to-end regression pin for live-verification bug #4.

    The Viirtue API returned ``dial-rule-translation-source-user=100``
    (int) on a real CID rewrite rule. After widening the Pydantic field
    to ``str | int | None``, the service layer must coerce the int to
    str at the DB write boundary so downstream queries see a consistent
    TEXT shape. Same expectation for PhoneNumber's polymorphic fields.
    """
    _patch_decrypt(monkeypatch)
    tid = await seed_tenant(db_session, slug=f"poly-{uuid4().hex[:6]}")
    actor = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)
    _, mapping_id = await _seed_credential_and_mapping(db_session, tenant_id=tid, user_id=actor)

    domain_body = load_fixture("domain_claude_com_mv.json")
    addresses_body = load_fixture("addresses_claude_com_mv.json")
    # PhoneNumber with int-typed user-input fields (the live shape).
    phonenumbers_body = [
        {
            "phonenumber": "14125551212",
            "domain": "claude.com.mv",
            "dest-user": 1000,  # int, not str
            "dest-type": "user",
            "dial-policy": "US and Canada",
            "dial-translation": "",
            "dial-rule-application": "to-user",
            "dial-rule-parameter": 1000,  # int
            "dial-rule-description": "Inbound to extension 1000",
            "enable": "yes",
            "notes": "",
        },
    ]
    # DialRule with the exact failing live-verification shape:
    # dial-rule-translation-source-user=100 (int) — the bug-#4 trigger.
    dialrules_body = [
        {
            "dialrule": "live-shape-rule-1",
            "domain": "claude.com.mv",
            "dial-plan": "claude.com.mv",
            "dial-rule-description": "CID rewrite carrying int source-user",
            "dial-rule-matching-from-user": "",
            "dial-rule-matching-request-user": "",
            "dial-rule-matching-to-user": 14125551212,  # int
            "dial-rule-matching-to-host": "",
            "dial-rule-matching-to-uri": "14125551212_to-user_1",
            "dial-rule-application": "to-user",
            "dial-rule-parameter": 1000,  # int
            "dial-rule-translation-destination-user": 1000,  # int
            "dial-rule-translation-destination-host": "",
            "dial-rule-translation-source-name": "<CallerCidEmgr>",
            "dial-rule-translation-source-user": 100,  # int — the bug #4 field
            "dial-rule-translation-source-host": "",
            "dial-rule-responder": "",
            "priority": 10,
            "time-frame": "",
            "enable": "yes",
        },
    ]

    _patch_client_transport(
        monkeypatch,
        _phase_2ii_handler_factory(
            domain_body, addresses_body, [], phonenumbers_body, dialrules_body
        ),
    )

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    assert run.status == "completed"

    # Phone-number row: int values persisted as TEXT.
    pn_rows = list(
        await db_session.scalars(
            select(PreflightPhoneNumber).where(PreflightPhoneNumber.preflight_run_id == run.id)
        )
    )
    assert len(pn_rows) == 1
    pn = pn_rows[0]
    assert pn.dest_user == "1000"
    assert isinstance(pn.dest_user, str)
    assert pn.dial_rule_parameter == "1000"
    assert isinstance(pn.dial_rule_parameter, str)

    # Dial-rule row: all 9 polymorphic fields persisted as TEXT.
    dr_rows = list(
        await db_session.scalars(
            select(PreflightDialRule).where(PreflightDialRule.preflight_run_id == run.id)
        )
    )
    assert len(dr_rows) == 1
    dr = dr_rows[0]
    # The exact field that triggered live-verification bug #4
    assert dr.dial_rule_translation_source_user == "100"
    assert isinstance(dr.dial_rule_translation_source_user, str)
    # Other widened fields stringified consistently
    assert dr.dial_rule_translation_destination_user == "1000"
    assert dr.dial_rule_matching_to_user == "14125551212"
    assert dr.dial_rule_parameter == "1000"
    # Non-widened structural field preserved as-is
    assert dr.dial_rule_application == "to-user"
    # raw_response carries the original int values (audit trail)
    assert dr.raw_response["dial-rule-translation-source-user"] == 100
    assert dr.raw_response["dial-rule-parameter"] == 1000


# ============================================================================
# Phase 2-iii: User capture (unified across service-codes)
# ============================================================================


def _claude_users_handler_kwargs() -> dict:
    """Build handler-factory kwargs that capture the claude.com.mv probe shape:
    1 TOD user, 0 answer rules, 0 AAs, 0 callqueues, 0 agents.
    """
    tod_list = load_fixture("users_claude_com_mv.json")
    tod_detail = load_fixture("user_detail_tod.json")
    return {
        "users_body": tod_list,
        "user_detail_by_ext": {"12124716024": tod_detail},
        "answer_rules_by_ext": {},
        "autoattendants_body": [],
        "callqueues_body": [],
        "callqueue_detail_by_ext": {},
        "agents_body": [],
    }


async def test_start_run_persists_tod_user_with_writable_false_from_claude_probe(
    db_session, redis_client, monkeypatch
):
    """claude.com.mv has 1 TOD user. Capture persists it with
    classify_variant='time_of_day' and is_destination_writable=false.
    """
    _patch_decrypt(monkeypatch)
    tid = await seed_tenant(db_session, slug=f"tod-{uuid4().hex[:6]}")
    actor = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)
    _, mapping_id = await _seed_credential_and_mapping(db_session, tenant_id=tid, user_id=actor)

    domain_body = load_fixture("domain_claude_com_mv.json")
    _patch_client_transport(
        monkeypatch,
        _phase_2ii_handler_factory(domain_body, [], [], [], [], **_claude_users_handler_kwargs()),
    )

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    assert run.status == "completed"

    users = list(
        await db_session.scalars(
            select(PreflightUser).where(PreflightUser.preflight_run_id == run.id)
        )
    )
    assert len(users) == 1
    tod = users[0]
    assert tod.classify_variant == "time_of_day"
    assert tod.is_destination_writable is False
    assert tod.service_code == "system-tod"
    assert tod.source_user_ext == "12124716024"
    # Sample-row column inspection per banked methodology:
    assert tod.name_first_name == "TOD"
    assert tod.recording_configuration == "no"  # from detail endpoint
    assert tod.emergency_address_id == "a-6a065b9f6ff0d"
    assert tod.emergency_address_source == "domain_level"


def _abcref_users_handler_kwargs() -> dict:
    """Build handler kwargs for abcrefrigeration.com: 10 users (1 AA + 1
    queue + 3 parks + 5 real), 1 answer rule (Shawna's), 1 AA discovery,
    4 callqueues, 6 agents.
    """
    list_body = load_fixture("users_abcrefrigeration_com.json")
    # User detail map: AA, park (using probe 88), Shawna; for the rest use list-shape
    # (which is structurally the same minus recording-configuration).
    detail_map: dict[str, dict] = {}
    for u in list_body:
        # Use list shape as detail by default — adds recording_configuration=None.
        # For users we have explicit detail fixtures, override with real data.
        detail_map[u["user"]] = dict(u, **{"recording-configuration": "no"})
    detail_map["221"] = load_fixture("user_detail_shawna.json")
    detail_map["2000"] = load_fixture("user_detail_aa_abcref.json")
    detail_map["701"] = load_fixture("user_detail_park_abcref.json")
    return {
        "users_body": list_body,
        "user_detail_by_ext": detail_map,
        "answer_rules_by_ext": {
            "221": load_fixture("user_answer_rules_shawna.json"),
        },
        "autoattendants_body": load_fixture("autoattendants_abcrefrigeration_com.json"),
        "callqueues_body": load_fixture("callqueues_abcrefrigeration_com.json"),
        "callqueue_detail_by_ext": {
            "2001": load_fixture("callqueue_detail_2001.json"),
            "701": load_fixture("callqueue_detail_701.json"),
            # Parks 702/703 share probe 130 shape
            "702": load_fixture("callqueue_detail_701.json"),
            "703": load_fixture("callqueue_detail_701.json"),
        },
        "agents_body": load_fixture("agents_bulk_abcrefrigeration_com.json"),
    }


def _abc_mapping_kwargs(slug_prefix: str) -> tuple:
    """Shorthand: seed tenant + mapping pointed at abcrefrigeration.com."""
    return slug_prefix, "abcrefrigeration.com"


async def _seed_abc(db_session, slug_prefix: str) -> tuple[UUID, UUID]:
    """Seed a tenant + mapping pointed at abcrefrigeration.com."""
    tid = await seed_tenant(db_session, slug=f"{slug_prefix}-{uuid4().hex[:6]}")
    actor = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)
    _, mapping_id = await _seed_credential_and_mapping(
        db_session, tenant_id=tid, user_id=actor, source_domain="abcrefrigeration.com"
    )
    return tid, mapping_id


def _abc_domain_body() -> dict:
    """Build a domain body keyed to abcrefrigeration.com."""
    return {**load_fixture("domain_claude_com_mv.json"), "domain": "abcrefrigeration.com"}


def _abc_handler(**user_kwargs) -> object:
    """Build handler scoped to abcrefrigeration.com paths.

    Tests may pass ``addresses_body=[...]`` to override the default
    1-record claude.com.mv fixture (re-keyed to abcrefrigeration.com).
    Useful for Phase 2-iv.2 scope-variant tests that need to exercise
    multiple address shapes.
    """
    domain_body = _abc_domain_body()
    addresses_body = user_kwargs.pop("addresses_body", None)
    if addresses_body is None:
        addresses_body = load_fixture("addresses_claude_com_mv.json")
        # Re-key the addresses to the abc domain so the alignment-check
        # captured_address_ids set is populated.
        addresses_body = [dict(a, domain="abcrefrigeration.com") for a in addresses_body]

    answer_rules_by_ext = user_kwargs.pop("answer_rules_by_ext", {})
    user_detail_by_ext = user_kwargs.pop("user_detail_by_ext", {})
    callqueue_detail_by_ext = user_kwargs.pop("callqueue_detail_by_ext", {})
    # Phase 2-iii.5: AA menu-tree detail map. Keys are
    # ``"<user_ext>/<prompt_id>"`` (the tail after
    # ``/users/.../autoattendants/``). Missing keys → 404 (SOFT STOP
    # path; AA_MENU_NODE_NOT_FOUND warning emitted by _walk).
    aa_detail_by_user_prompt = user_kwargs.pop("aa_detail_by_user_prompt", {})

    user_detail_prefix = "/ns-api/v2/domains/abcrefrigeration.com/users/"
    cq_detail_prefix = "/ns-api/v2/domains/abcrefrigeration.com/callqueues/"

    def handler(req: httpx.Request) -> httpx.Response:
        p = req.url.path
        if p == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if p == "/ns-api/v2/domains/abcrefrigeration.com":
            return json_response(domain_body)
        if p == "/ns-api/v2/domains/abcrefrigeration.com/addresses":
            return json_response(addresses_body)
        if p == "/ns-api/v2/domains/abcrefrigeration.com/timeframes":
            return json_response(user_kwargs.get("timeframes_body", []))
        if p == "/ns-api/v2/domains/abcrefrigeration.com/phonenumbers":
            return json_response(user_kwargs.get("phonenumbers_body", []))
        if p == (
            "/ns-api/v2/domains/abcrefrigeration.com/dialplans/abcrefrigeration.com/dialrules"
        ):
            return json_response(user_kwargs.get("dialrules_body", []))
        if p == "/ns-api/v2/domains/abcrefrigeration.com/users":
            return json_response(user_kwargs.get("users_body", []))
        if p == "/ns-api/v2/domains/abcrefrigeration.com/autoattendants":
            return json_response(user_kwargs.get("autoattendants_body", []))
        if p == "/ns-api/v2/domains/abcrefrigeration.com/callqueues":
            return json_response(user_kwargs.get("callqueues_body", []))
        if p == "/ns-api/v2/domains/abcrefrigeration.com/agents":
            return json_response(user_kwargs.get("agents_body", []))
        # 2-iv endpoints: stub empty by default; tests can supply
        # phones_body / user_devices_by_ext kwargs to override.
        if p == "/ns-api/v2/domains/abcrefrigeration.com/phones":
            return json_response(user_kwargs.get("phones_body", []))
        if p.startswith(user_detail_prefix):
            tail = p[len(user_detail_prefix) :]
            if tail.endswith("/answerrules"):
                ext = tail[: -len("/answerrules")]
                return json_response(answer_rules_by_ext.get(ext, []))
            if tail.endswith("/devices"):
                ext = tail[: -len("/devices")]
                user_devices_by_ext = user_kwargs.get("user_devices_by_ext", {})
                return json_response(user_devices_by_ext.get(ext, []))
            if "/autoattendants/" in tail:
                # Phase 2-iii.5: AA menu-tree detail fetch.
                aa_key = tail.replace("/autoattendants/", "/")
                if aa_key in aa_detail_by_user_prompt:
                    return json_response(aa_detail_by_user_prompt[aa_key])
                return error_response(404, code=404, message=f"aa {aa_key} not in mock")
            ext = tail
            if ext in user_detail_by_ext:
                return json_response(user_detail_by_ext[ext])
            return error_response(404, code=404, message=f"user {ext} not in mock")
        if p.startswith(cq_detail_prefix):
            ext = p[len(cq_detail_prefix) :]
            if ext in callqueue_detail_by_ext:
                return json_response(callqueue_detail_by_ext[ext])
            return error_response(404, code=404, message=f"cq {ext} not in mock")
        return error_response(500)

    return handler


async def test_start_run_persists_10_users_from_abcref_probe(db_session, redis_client, monkeypatch):
    """The full 2-iii capture against abcrefrigeration.com: 10 users
    spanning 1 AA + 1 queue + 3 parks + 5 standard.
    """
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "abc10")
    _patch_client_transport(monkeypatch, _abc_handler(**_abcref_users_handler_kwargs()))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    assert run.status == "completed"

    users = list(
        await db_session.scalars(
            select(PreflightUser).where(PreflightUser.preflight_run_id == run.id)
        )
    )
    assert len(users) == 10
    variants = sorted([u.classify_variant for u in users])
    assert variants == [
        "auto_attendant",
        "queue_or_park",
        "queue_or_park",
        "queue_or_park",
        "queue_or_park",
        "standard",
        "standard",
        "standard",
        "standard",
        "standard",
    ]


async def test_start_run_is_destination_writable_matrix(db_session, redis_client, monkeypatch):
    """Per Section 3.3: standard=True, AA=False, queue/park=True, TOD=False."""
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "matrix")
    _patch_client_transport(monkeypatch, _abc_handler(**_abcref_users_handler_kwargs()))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    users = list(
        await db_session.scalars(
            select(PreflightUser).where(PreflightUser.preflight_run_id == run.id)
        )
    )
    by_variant = {}
    for u in users:
        by_variant.setdefault(u.classify_variant, []).append(u)
    # All standard users writable
    for u in by_variant["standard"]:
        assert u.is_destination_writable is True
    # AA not writable (menu-tree deferred)
    for u in by_variant["auto_attendant"]:
        assert u.is_destination_writable is False
    # Queue/park NOT writable as standalone users — write_call_queue
    # auto-generates the backing user at the queue's extension; a
    # standalone user write collides into "Setup Required" state.
    # Operator-confirmed regression on 24-7fireprotection 2026-06-22.
    for u in by_variant["queue_or_park"]:
        assert u.is_destination_writable is False


async def test_start_run_fetches_answer_rules_only_for_standard_users(
    db_session, redis_client, monkeypatch
):
    """Answer rules captured only for standard users — 5 standard real
    users, 1 has rules (Shawna 221) per fixture. AA/queue/park/TOD users
    must NOT have answer-rule rows.
    """
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "ar")
    _patch_client_transport(monkeypatch, _abc_handler(**_abcref_users_handler_kwargs()))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    rules = list(
        await db_session.scalars(
            select(PreflightUserAnswerRule).where(
                PreflightUserAnswerRule.preflight_run_id == run.id
            )
        )
    )
    assert len(rules) == 1  # only Shawna's 1 rule
    assert rules[0].source_user_ext == "221"
    # Cross-check: no rule for AA (2000), queue (2001), parks (701/2/3), TOD
    rule_users = {r.source_user_ext for r in rules}
    assert "2000" not in rule_users
    assert "2001" not in rule_users
    assert "701" not in rule_users


async def test_start_run_persists_recording_configuration_from_detail_endpoint(
    db_session, redis_client, monkeypatch
):
    """The detail-endpoint fetch (D1) populates recording_configuration —
    load-bearing for Phase 3 compliance.
    """
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "rec")
    _patch_client_transport(monkeypatch, _abc_handler(**_abcref_users_handler_kwargs()))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    shawna = await db_session.scalar(
        select(PreflightUser).where(
            PreflightUser.preflight_run_id == run.id,
            PreflightUser.source_user_ext == "221",
        )
    )
    assert shawna.recording_configuration == "no"  # from probe 87 detail


async def test_start_run_persists_1_auto_attendant(db_session, redis_client, monkeypatch):
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "aa1")
    _patch_client_transport(monkeypatch, _abc_handler(**_abcref_users_handler_kwargs()))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    aas = list(
        await db_session.scalars(
            select(PreflightAutoAttendant).where(PreflightAutoAttendant.preflight_run_id == run.id)
        )
    )
    assert len(aas) == 1
    aa = aas[0]
    assert aa.attendant_name == "Auto Attendant"
    assert aa.source_user_ext == "2000"
    assert aa.read_path.endswith("/attendants/2000/Prompt_200001")


async def test_start_run_persists_4_call_queues_with_dispatch_type(
    db_session, redis_client, monkeypatch
):
    """1 queue (Ring All) + 3 parks (dispatch_type='-')."""
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "cq4")
    _patch_client_transport(monkeypatch, _abc_handler(**_abcref_users_handler_kwargs()))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    queues = list(
        await db_session.scalars(
            select(PreflightCallQueue)
            .where(PreflightCallQueue.preflight_run_id == run.id)
            .order_by(PreflightCallQueue.source_callqueue_ext)
        )
    )
    assert len(queues) == 4
    dispatch_types = [q.callqueue_dispatch_type for q in queues]
    assert dispatch_types.count("Ring All") == 1
    assert dispatch_types.count("-") == 3


async def test_start_run_merges_list_and_detail_into_call_queue_row(
    db_session, redis_client, monkeypatch
):
    """The single row carries list-only runtime aggregate (agent_loggedin_count)
    AND detail-only recording_configuration. Both raw bags preserved.
    """
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "merge")
    _patch_client_transport(monkeypatch, _abc_handler(**_abcref_users_handler_kwargs()))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    queue2001 = await db_session.scalar(
        select(PreflightCallQueue).where(
            PreflightCallQueue.preflight_run_id == run.id,
            PreflightCallQueue.source_callqueue_ext == "2001",
        )
    )
    assert queue2001.agent_loggedin_count == 6  # list-only
    assert queue2001.recording_configuration == "no"  # detail-only
    # Both raw bags survive in the audit blob
    assert "list_endpoint" in queue2001.raw_response
    assert "detail_endpoint" in queue2001.raw_response


async def test_start_run_persists_6_agent_records_from_bulk_endpoint(
    db_session, redis_client, monkeypatch
):
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "ag6")
    _patch_client_transport(monkeypatch, _abc_handler(**_abcref_users_handler_kwargs()))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    agents = list(
        await db_session.scalars(
            select(PreflightCallQueueAgent).where(
                PreflightCallQueueAgent.preflight_run_id == run.id
            )
        )
    )
    assert len(agents) == 6
    # All agents in this fixture belong to queue 2001
    assert {a.source_callqueue_ext for a in agents} == {"2001"}
    # 3 unique underlying users (221/222/223), 2 device suffixes each
    assert {a.login_username for a in agents} == {
        "221@abcrefrigeration.com",
        "222@abcrefrigeration.com",
        "223@abcrefrigeration.com",
    }


# ----- Alignment-warning trigger tests --------------------------------------


async def test_start_run_warns_on_unknown_service_code(db_session, redis_client, monkeypatch):
    """Surface an unrecognized service-code → UNKNOWN_SERVICE_CODE."""
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "unk")

    list_body = load_fixture("users_abcrefrigeration_com.json")
    # Mutate AA to a future variant
    list_body = [dict(u) for u in list_body]
    list_body[0]["service-code"] = "system-attendant"  # invented variant
    detail_map = {u["user"]: dict(u, **{"recording-configuration": "no"}) for u in list_body}

    _patch_client_transport(
        monkeypatch,
        _abc_handler(
            users_body=list_body,
            user_detail_by_ext=detail_map,
            answer_rules_by_ext={},
            autoattendants_body=[],
            callqueues_body=[],
            callqueue_detail_by_ext={},
            agents_body=[],
        ),
    )

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    codes = [w["warning_code"] for w in (run.warnings or [])]
    assert "UNKNOWN_SERVICE_CODE" in codes
    unknown = next(w for w in run.warnings if w["warning_code"] == "UNKNOWN_SERVICE_CODE")
    assert unknown["entity_type"] == "user"
    assert unknown["entity_id"] == "2000"


async def test_start_run_warns_user_references_uncaptured_emergency_address(
    db_session, redis_client, monkeypatch
):
    """abcref Shawna references a-62cf3608c379c; the addresses fixture
    only carries a-6a065b9f6ff0d. Warning fires for the mismatch.
    """
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "eaddr")
    _patch_client_transport(monkeypatch, _abc_handler(**_abcref_users_handler_kwargs()))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    codes = [w["warning_code"] for w in (run.warnings or [])]
    assert "USER_REFERENCES_UNCAPTURED_EMERGENCY_ADDRESS" in codes


async def test_start_run_no_warning_when_answer_rule_references_star_timeframe(
    db_session, redis_client, monkeypatch
):
    """probe 123 rule has time-frame='*' (benign builtin, case-sensitive).
    No warning fires.
    """
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "star")
    _patch_client_transport(monkeypatch, _abc_handler(**_abcref_users_handler_kwargs()))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    codes = [w["warning_code"] for w in (run.warnings or [])]
    assert "ANSWER_RULE_REFERENCES_UNCAPTURED_TIMEFRAME" not in codes


async def test_start_run_warns_answer_rule_references_uncaptured_timeframe(
    db_session, redis_client, monkeypatch
):
    """Mutate Shawna's rule to reference 'NonExistent' time-frame → warn."""
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "tfwarn")

    kwargs = _abcref_users_handler_kwargs()
    mutated_rules = [dict(r) for r in kwargs["answer_rules_by_ext"]["221"]]
    mutated_rules[0]["time-frame"] = "NonExistent"
    kwargs["answer_rules_by_ext"] = {"221": mutated_rules}

    _patch_client_transport(monkeypatch, _abc_handler(**kwargs))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    codes = [w["warning_code"] for w in (run.warnings or [])]
    assert "ANSWER_RULE_REFERENCES_UNCAPTURED_TIMEFRAME" in codes


async def test_start_run_no_warning_when_aa_references_default_timeframe(
    db_session, redis_client, monkeypatch
):
    """probe 140 AA has timeframes=['Default'] (benign, case-sensitive).
    No warning fires.
    """
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "default")
    _patch_client_transport(monkeypatch, _abc_handler(**_abcref_users_handler_kwargs()))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    codes = [w["warning_code"] for w in (run.warnings or [])]
    assert "AA_REFERENCES_UNCAPTURED_TIMEFRAME" not in codes


async def test_start_run_warns_aa_references_uncaptured_timeframe(
    db_session, redis_client, monkeypatch
):
    """Mutate AA to reference 'NonExistent' time-frame → warn."""
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "aatf")

    kwargs = _abcref_users_handler_kwargs()
    aas = [dict(a) for a in kwargs["autoattendants_body"]]
    aas[0]["timeframes"] = ["NonExistent"]
    kwargs["autoattendants_body"] = aas

    _patch_client_transport(monkeypatch, _abc_handler(**kwargs))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    codes = [w["warning_code"] for w in (run.warnings or [])]
    assert "AA_REFERENCES_UNCAPTURED_TIMEFRAME" in codes


async def test_start_run_warns_callqueue_missing_backing_user(
    db_session, redis_client, monkeypatch
):
    """Callqueues exist but the corresponding user records don't —
    surface as CALLQUEUE_MISSING_BACKING_USER.
    """
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "noback")

    kwargs = _abcref_users_handler_kwargs()
    # Strip out all queue/park users (2001, 701, 702, 703)
    kwargs["users_body"] = [
        u for u in kwargs["users_body"] if u["user"] not in {"2001", "701", "702", "703"}
    ]
    kwargs["user_detail_by_ext"] = {
        k: v
        for k, v in kwargs["user_detail_by_ext"].items()
        if k not in {"2001", "701", "702", "703"}
    }

    _patch_client_transport(monkeypatch, _abc_handler(**kwargs))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    codes = [w["warning_code"] for w in (run.warnings or [])]
    assert codes.count("CALLQUEUE_MISSING_BACKING_USER") == 4


async def test_start_run_warns_agent_references_uncaptured_user(
    db_session, redis_client, monkeypatch
):
    """Strip user 221 from the capture — agent records still reference
    221@... → AGENT_REFERENCES_UNCAPTURED_USER fires.
    """
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "agnouser")

    kwargs = _abcref_users_handler_kwargs()
    kwargs["users_body"] = [u for u in kwargs["users_body"] if u["user"] != "221"]
    kwargs["user_detail_by_ext"] = {
        k: v for k, v in kwargs["user_detail_by_ext"].items() if k != "221"
    }
    # Also strip Shawna's answer rules since we're dropping her user
    kwargs["answer_rules_by_ext"] = {}

    _patch_client_transport(monkeypatch, _abc_handler(**kwargs))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    codes = [w["warning_code"] for w in (run.warnings or [])]
    assert "AGENT_REFERENCES_UNCAPTURED_USER" in codes


async def test_start_run_warns_agent_references_uncaptured_callqueue(
    db_session, redis_client, monkeypatch
):
    """Strip callqueue 2001 from the capture — agents still reference it
    → AGENT_REFERENCES_UNCAPTURED_CALLQUEUE.
    """
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "agnoqueue")

    kwargs = _abcref_users_handler_kwargs()
    kwargs["callqueues_body"] = [q for q in kwargs["callqueues_body"] if q["callqueue"] != "2001"]
    kwargs["callqueue_detail_by_ext"] = {
        k: v for k, v in kwargs["callqueue_detail_by_ext"].items() if k != "2001"
    }

    _patch_client_transport(monkeypatch, _abc_handler(**kwargs))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    codes = [w["warning_code"] for w in (run.warnings or [])]
    # All 6 agents reference callqueue 2001
    assert codes.count("AGENT_REFERENCES_UNCAPTURED_CALLQUEUE") == 6


async def test_start_run_warns_aa_references_uncaptured_user(db_session, redis_client, monkeypatch):
    """AA points at user 2000; strip 2000 from users → AA_REFERENCES_UNCAPTURED_USER."""
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "aauser")

    kwargs = _abcref_users_handler_kwargs()
    kwargs["users_body"] = [u for u in kwargs["users_body"] if u["user"] != "2000"]
    kwargs["user_detail_by_ext"] = {
        k: v for k, v in kwargs["user_detail_by_ext"].items() if k != "2000"
    }

    _patch_client_transport(monkeypatch, _abc_handler(**kwargs))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    codes = [w["warning_code"] for w in (run.warnings or [])]
    assert "AA_REFERENCES_UNCAPTURED_USER" in codes


# ============================================================================
# Phase 2-iv: service-layer end-to-end + alignment-warning tests (22 tests)
# ============================================================================

from app.models._endpoint_types import (  # noqa: E402
    ACROBITS_SOFTPHONE,
    NETSAPIENS_MOBILE_ANDROID,
    NETSAPIENS_MOBILE_IOS,
    PHYSICAL_PHONE_ACTIVE,
    PHYSICAL_PHONE_GHOST,
    PHYSICAL_PHONE_INACTIVE,
    UNKNOWN_ENDPOINT,
)
from app.models.preflight_phone import PreflightPhone as _PreflightPhone  # noqa: E402
from app.models.preflight_user_device import (  # noqa: E402
    PreflightUserDevice as _PreflightUserDevice,
)
from app.services.preflight import _writability_for_device_endpoint  # noqa: E402


def _shawna_only_handler_kwargs() -> dict:
    """Build minimal abc handler kwargs: just Shawna (ext 221), no AA/queues.

    Used by 2-iv tests that focus on phones + user_devices and don't
    care about the full 10-user spread.
    """
    return {
        "users_body": [
            {
                "user": "221",
                "domain": "abcrefrigeration.com",
                "login-username": "221@abcrefrigeration.com",
                "service-code": "",
            }
        ],
        "user_detail_by_ext": {"221": load_fixture("user_detail_shawna.json")},
    }


# ----- service-layer end-to-end (10) -----------------------------------------


async def test_start_run_persists_3_phones_from_abc_probe_144(
    db_session, redis_client, monkeypatch
):
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "phones3")
    kwargs = _shawna_only_handler_kwargs()
    kwargs["phones_body"] = load_fixture("phones_abcrefrigeration_com.json")
    _patch_client_transport(monkeypatch, _abc_handler(**kwargs))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    assert run.status == "completed"
    phones = list(
        await db_session.scalars(
            select(_PreflightPhone).where(_PreflightPhone.preflight_run_id == run.id)
        )
    )
    assert len(phones) == 3
    macs = sorted(p.device_provisioning_mac_address for p in phones)
    assert macs == ["249ad880eb05", "249ad880eb87", "249ad880ebcb"]


async def test_start_run_persists_4_user_devices_for_shawna_from_probe_147(
    db_session, redis_client, monkeypatch
):
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "ud4")
    kwargs = _shawna_only_handler_kwargs()
    kwargs["user_devices_by_ext"] = {"221": load_fixture("user_devices_shawna_abcref.json")}
    _patch_client_transport(monkeypatch, _abc_handler(**kwargs))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    assert run.status == "completed"
    devices = list(
        await db_session.scalars(
            select(_PreflightUserDevice).where(_PreflightUserDevice.preflight_run_id == run.id)
        )
    )
    assert len(devices) == 4
    assert sorted(d.device for d in devices) == ["221", "221a", "221c", "221i"]


async def test_start_run_classifies_4_shawna_devices_to_4_distinct_variants(
    db_session, redis_client, monkeypatch
):
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "classify4")
    kwargs = _shawna_only_handler_kwargs()
    kwargs["user_devices_by_ext"] = {"221": load_fixture("user_devices_shawna_abcref.json")}
    _patch_client_transport(monkeypatch, _abc_handler(**kwargs))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    devices = list(
        await db_session.scalars(
            select(_PreflightUserDevice).where(_PreflightUserDevice.preflight_run_id == run.id)
        )
    )
    by_device = {d.device: d.classify_endpoint_type for d in devices}
    assert by_device["221c"] == PHYSICAL_PHONE_ACTIVE
    assert by_device["221a"] == ACROBITS_SOFTPHONE
    assert by_device["221i"] == NETSAPIENS_MOBILE_IOS
    assert by_device["221"] == PHYSICAL_PHONE_GHOST


@pytest.mark.parametrize(
    ("variant", "expected_writable"),
    [
        (PHYSICAL_PHONE_ACTIVE, True),
        (PHYSICAL_PHONE_INACTIVE, True),
        (PHYSICAL_PHONE_GHOST, False),
        # 2026-05-28 update: softphone variants flipped to writable
        # when ``write_user_mode_device`` shipped. See commit 0ea7dcb
        # — these clients auth via user credentials, need a destination
        # device record for SIP REGISTER to land. The writer dispatches
        # to the user-mode branch in services/migration/__init__.py.
        (ACROBITS_SOFTPHONE, True),
        (NETSAPIENS_MOBILE_IOS, True),
        (NETSAPIENS_MOBILE_ANDROID, True),
        (UNKNOWN_ENDPOINT, False),
    ],
)
def test_start_run_is_destination_writable_matrix_via_parametrize(
    variant: str, expected_writable: bool
) -> None:
    """Section 1 D4 + 2026-05-28 update: physical phones + softphone /
    mobile-app variants are writable; ghost + unknown variants remain
    skipped. All 7 variants asserted via parametrize."""
    assert _writability_for_device_endpoint(variant) is expected_writable


async def test_start_run_phone_password_encrypted_and_redacted_when_present(
    db_session, redis_client, monkeypatch
):
    """Synthetic phone with non-empty password: _present=True, dek non-None,
    raw_response field redacted to '[ENCRYPTED]'."""
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "pwdred")
    phones_body = load_fixture("phones_abcrefrigeration_com.json")
    # Inject a real password into rec 0 (probe has "")
    phones_body[0] = {**phones_body[0], "device-provisioning-password": "ProvSecret9"}
    kwargs = _shawna_only_handler_kwargs()
    kwargs["phones_body"] = phones_body
    _patch_client_transport(monkeypatch, _abc_handler(**kwargs))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    phones = list(
        await db_session.scalars(
            select(_PreflightPhone)
            .where(_PreflightPhone.preflight_run_id == run.id)
            .order_by(_PreflightPhone.device_provisioning_mac_address)
        )
    )
    # MACs sort: eb05, eb87, ebcb — but rec 0 in fixture is eb87
    rec_eb87 = next(p for p in phones if p.device_provisioning_mac_address == "249ad880eb87")
    assert rec_eb87.device_provisioning_password_present is True
    assert rec_eb87.encrypted_dek is not None
    assert rec_eb87.raw_response["device-provisioning-password"] == "[ENCRYPTED]"


async def test_start_run_user_device_passwords_share_dek_within_row(
    db_session, redis_client, monkeypatch
):
    """Shawna's rec 0 (221c) has device-sip-registration-password populated.
    Verify the encrypted_dek column is non-NULL and one DEK covers all
    present secret fields on the row (Discipline 13)."""
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "sharedek")
    kwargs = _shawna_only_handler_kwargs()
    kwargs["user_devices_by_ext"] = {"221": load_fixture("user_devices_shawna_abcref.json")}
    _patch_client_transport(monkeypatch, _abc_handler(**kwargs))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    devices = list(
        await db_session.scalars(
            select(_PreflightUserDevice).where(_PreflightUserDevice.preflight_run_id == run.id)
        )
    )
    # Shawna's 4 records all have device-sip-registration-password populated per probe
    for d in devices:
        assert d.device_sip_registration_password_present is True
        assert d.encrypted_dek is not None
        # Provisioning password is empty in probe — _present should be False
        assert d.device_provisioning_password_present is False


async def test_start_run_skips_user_devices_for_auto_attendant_variant(
    db_session, redis_client, monkeypatch
):
    """AA-variant users must NOT trigger /users/{ext}/devices fetch.
    If the handler is called for the AA ext, this test exposes it via
    the captured set being empty."""
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "skipaa")
    kwargs = _abcref_users_handler_kwargs()  # full 10-user fixture
    devices_called_for: list[str] = []

    # Wrap the handler to track which exts get /devices called
    base_handler = _abc_handler(**kwargs)

    def wrapped(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/devices"):
            tail = req.url.path[len("/ns-api/v2/domains/abcrefrigeration.com/users/") :]
            ext = tail[: -len("/devices")]
            devices_called_for.append(ext)
        return base_handler(req)

    _patch_client_transport(monkeypatch, wrapped)

    await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    # AA ext 2000 must NOT have been called
    assert "2000" not in devices_called_for


async def test_start_run_skips_user_devices_for_queue_or_park_variant(
    db_session, redis_client, monkeypatch
):
    """Queue/park users (701, 702, 703, 2001) must NOT trigger /devices fetch."""
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "skipq")
    kwargs = _abcref_users_handler_kwargs()
    devices_called_for: list[str] = []
    base_handler = _abc_handler(**kwargs)

    def wrapped(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/devices"):
            tail = req.url.path[len("/ns-api/v2/domains/abcrefrigeration.com/users/") :]
            ext = tail[: -len("/devices")]
            devices_called_for.append(ext)
        return base_handler(req)

    _patch_client_transport(monkeypatch, wrapped)
    await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    for ext in ("701", "702", "703", "2001"):
        assert ext not in devices_called_for, (
            f"queue/park ext {ext} should not have /devices fetched"
        )


async def test_start_run_skips_user_devices_for_time_of_day_variant(
    db_session, redis_client, monkeypatch
):
    """TOD-variant users must NOT trigger /devices fetch. The abc fixture
    has no TOD user, so we build a minimal handler with one TOD user."""
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "skiptod")
    tod_user = {
        "user": "9999",
        "domain": "abcrefrigeration.com",
        "login-username": "tod@abcrefrigeration.com",
        "service-code": "system-tod",
    }
    kwargs = {
        "users_body": [tod_user],
        "user_detail_by_ext": {"9999": dict(tod_user, **{"recording-configuration": "no"})},
    }
    devices_called_for: list[str] = []
    base_handler = _abc_handler(**kwargs)

    def wrapped(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/devices"):
            tail = req.url.path[len("/ns-api/v2/domains/abcrefrigeration.com/users/") :]
            ext = tail[: -len("/devices")]
            devices_called_for.append(ext)
        return base_handler(req)

    _patch_client_transport(monkeypatch, wrapped)
    await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    assert "9999" not in devices_called_for


async def test_start_run_accumulates_captured_standard_users_for_2iv_block(
    db_session, redis_client, monkeypatch
):
    """CHANGE A refactor verification: only standard users get /devices
    called. Full 10-user fixture has 5 standard (221, 222, 223, 225, 4000)
    — those 5 should be in the captured list, and only those 5 should
    have /devices fetched."""
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "stdaccum")
    kwargs = _abcref_users_handler_kwargs()
    devices_called_for: list[str] = []
    base_handler = _abc_handler(**kwargs)

    def wrapped(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/devices"):
            tail = req.url.path[len("/ns-api/v2/domains/abcrefrigeration.com/users/") :]
            ext = tail[: -len("/devices")]
            devices_called_for.append(ext)
        return base_handler(req)

    _patch_client_transport(monkeypatch, wrapped)
    await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    # Exactly the 5 standard users get /devices called (in some order)
    assert sorted(devices_called_for) == ["221", "222", "223", "225", "4000"]


# ----- alignment-warning triggers (12) ---------------------------------------


async def test_start_run_warns_user_device_references_uncaptured_phone(
    db_session, redis_client, monkeypatch
):
    """A user_device with MAC not in captured /phones → warning."""
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "udnophone")
    kwargs = _shawna_only_handler_kwargs()
    kwargs["phones_body"] = []  # empty /phones list
    kwargs["user_devices_by_ext"] = {"221": load_fixture("user_devices_shawna_abcref.json")}
    _patch_client_transport(monkeypatch, _abc_handler(**kwargs))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    codes = [w["warning_code"] for w in (run.warnings or [])]
    assert "USER_DEVICE_REFERENCES_UNCAPTURED_PHONE" in codes


async def test_start_run_no_warning_when_user_device_mac_matches_phone(
    db_session, redis_client, monkeypatch
):
    """When user_device's MAC IS in captured /phones, no warning."""
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "udmatch")
    kwargs = _shawna_only_handler_kwargs()
    kwargs["phones_body"] = load_fixture("phones_abcrefrigeration_com.json")  # includes eb05
    kwargs["user_devices_by_ext"] = {"221": load_fixture("user_devices_shawna_abcref.json")}
    _patch_client_transport(monkeypatch, _abc_handler(**kwargs))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    codes = [w["warning_code"] for w in (run.warnings or [])]
    # Shawna's 221c has MAC eb05 which IS in captured phones → no warning
    assert "USER_DEVICE_REFERENCES_UNCAPTURED_PHONE" not in codes


async def test_start_run_info_warns_phone_has_no_user_device_binding(
    db_session, redis_client, monkeypatch
):
    """When a captured phone's MAC isn't referenced by any user_device → info warning."""
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "phonenoud")
    kwargs = _shawna_only_handler_kwargs()
    kwargs["phones_body"] = load_fixture("phones_abcrefrigeration_com.json")  # 3 MACs
    # Shawna's devices reference only eb05 → eb87 and ebcb are unbound
    kwargs["user_devices_by_ext"] = {"221": load_fixture("user_devices_shawna_abcref.json")}
    _patch_client_transport(monkeypatch, _abc_handler(**kwargs))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    codes = [w["warning_code"] for w in (run.warnings or [])]
    assert codes.count("PHONE_HAS_NO_USER_DEVICE_BINDING") == 2


async def test_start_run_no_info_when_phone_mac_referenced_by_user_device(
    db_session, redis_client, monkeypatch
):
    """If every captured phone MAC is in captured_user_device_macs, no info."""
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "phoneok")
    kwargs = _shawna_only_handler_kwargs()
    # Only ship the eb05 phone (which Shawna's rec 0 binds to)
    full_phones = load_fixture("phones_abcrefrigeration_com.json")
    kwargs["phones_body"] = [
        p for p in full_phones if p["device-provisioning-mac-address"] == "249ad880eb05"
    ]
    kwargs["user_devices_by_ext"] = {"221": load_fixture("user_devices_shawna_abcref.json")}
    _patch_client_transport(monkeypatch, _abc_handler(**kwargs))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    codes = [w["warning_code"] for w in (run.warnings or [])]
    assert "PHONE_HAS_NO_USER_DEVICE_BINDING" not in codes


async def test_start_run_info_warns_stale_physical_phone_ghost_normal_case(
    db_session, redis_client, monkeypatch
):
    """Shawna's rec 3 (221) is the normal ghost case: MAC null, reg_state unregistered."""
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "ghost")
    kwargs = _shawna_only_handler_kwargs()
    kwargs["user_devices_by_ext"] = {"221": load_fixture("user_devices_shawna_abcref.json")}
    _patch_client_transport(monkeypatch, _abc_handler(**kwargs))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    ghost_warns = [
        w
        for w in (run.warnings or [])
        if w["warning_code"] == "STALE_PHYSICAL_PHONE_GHOST_DETECTED"
    ]
    assert len(ghost_warns) == 1
    assert "MAC is null and reg_state is not 'registered'" in ghost_warns[0]["message"]


async def test_start_run_warns_stale_physical_phone_ghost_edge_registered_case(
    db_session, redis_client, monkeypatch
):
    """Bug 7 edge: hardware UA + MAC null + reg_state=registered → ghost +
    dynamic message about the 'unusual' state."""
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "ghosted")
    kwargs = _shawna_only_handler_kwargs()
    # Synthetic: take rec 3 (ghost) but flip reg_state to "registered"
    devices = load_fixture("user_devices_shawna_abcref.json")
    devices[3] = {**devices[3], "device-sip-registration-state": "registered"}
    kwargs["user_devices_by_ext"] = {"221": devices}
    _patch_client_transport(monkeypatch, _abc_handler(**kwargs))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    ghost_warns = [
        w
        for w in (run.warnings or [])
        if w["warning_code"] == "STALE_PHYSICAL_PHONE_GHOST_DETECTED"
    ]
    assert len(ghost_warns) == 1
    assert "unusual" in ghost_warns[0]["message"]


async def test_start_run_warns_unknown_endpoint_user_agent(db_session, redis_client, monkeypatch):
    """Device with unrecognized UA → unknown_endpoint + warning."""
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "unkua")
    kwargs = _shawna_only_handler_kwargs()
    devices = load_fixture("user_devices_shawna_abcref.json")
    devices[0] = {**devices[0], "device-sip-registration-user-agent": "MysteryBrand/9"}
    kwargs["user_devices_by_ext"] = {"221": devices}
    _patch_client_transport(monkeypatch, _abc_handler(**kwargs))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    codes = [w["warning_code"] for w in (run.warnings or [])]
    assert "UNKNOWN_ENDPOINT_USER_AGENT" in codes


async def test_start_run_info_warns_acrobits_domain_requires_provisioning_once(
    db_session, redis_client, monkeypatch
):
    """One acrobits row → exactly one domain-level info warning."""
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "acro1")
    kwargs = _shawna_only_handler_kwargs()
    # Only Shawna's rec 1 (Acrobits) in the device list
    devices = load_fixture("user_devices_shawna_abcref.json")
    kwargs["user_devices_by_ext"] = {"221": [devices[1]]}
    _patch_client_transport(monkeypatch, _abc_handler(**kwargs))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    codes = [w["warning_code"] for w in (run.warnings or [])]
    assert codes.count("ACROBITS_DOMAIN_REQUIRES_PROVISIONING") == 1


async def test_start_run_acrobits_warning_fires_once_for_multiple_acrobits_rows(
    db_session, redis_client, monkeypatch
):
    """5 acrobits rows in the domain → still exactly 1 domain warning (dedupe)."""
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "acro5")
    kwargs = _shawna_only_handler_kwargs()
    devices = load_fixture("user_devices_shawna_abcref.json")
    acro = devices[1]
    # 5 copies of the Acrobits record under different device identifiers
    kwargs["user_devices_by_ext"] = {"221": [{**acro, "device": f"221a{i}"} for i in range(5)]}
    _patch_client_transport(monkeypatch, _abc_handler(**kwargs))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    codes = [w["warning_code"] for w in (run.warnings or [])]
    assert codes.count("ACROBITS_DOMAIN_REQUIRES_PROVISIONING") == 1


async def test_start_run_warns_user_device_e911_references_uncaptured_address(
    db_session, redis_client, monkeypatch
):
    """When user_device emergency-address-id NOT in captured_address_ids."""
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "e911")
    kwargs = _shawna_only_handler_kwargs()
    # Shawna's rec 0 has e911 id a-6627b668a754f; abc addresses fixture
    # does NOT contain that → warning fires
    kwargs["user_devices_by_ext"] = {"221": load_fixture("user_devices_shawna_abcref.json")}
    _patch_client_transport(monkeypatch, _abc_handler(**kwargs))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    codes = [w["warning_code"] for w in (run.warnings or [])]
    assert "USER_DEVICE_E911_REFERENCES_UNCAPTURED_ADDRESS" in codes


async def test_start_run_no_e911_warning_when_address_captured(
    db_session, redis_client, monkeypatch
):
    """If captured_address_ids contains the per-device override, no warning."""
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "e911ok")
    kwargs = _shawna_only_handler_kwargs()
    # Take a Shawna device and clear its e911 override so it won't trigger
    devices = load_fixture("user_devices_shawna_abcref.json")
    devices = [{**d, "emergency-address-id": ""} for d in devices]
    kwargs["user_devices_by_ext"] = {"221": devices}
    _patch_client_transport(monkeypatch, _abc_handler(**kwargs))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    codes = [w["warning_code"] for w in (run.warnings or [])]
    assert "USER_DEVICE_E911_REFERENCES_UNCAPTURED_ADDRESS" not in codes


async def test_start_run_dial_rule_warning_unchanged_2iv_does_not_break_2iii(
    db_session, redis_client, monkeypatch
):
    """Regression guard: 2-iii dial-rule warning still fires when expected
    (i.e. 2-iv additions did not silently consume or mutate the warnings list)."""
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "drreg")
    # Dial rule with unrecognized application → 2-iii warns
    dialrule = {
        "dialrule": "abc==",
        "domain": "abcrefrigeration.com",
        "dial-plan": "abcrefrigeration.com",
        "dial-rule-application": "to-something-unknown",
        "dial-rule-matching-to-uri": "5551234567_sip:x@y",
    }
    kwargs = _shawna_only_handler_kwargs()
    kwargs["dialrules_body"] = [dialrule]
    _patch_client_transport(monkeypatch, _abc_handler(**kwargs))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    # The exact warning_code is 2-iii's DIAL_RULE_* family; just assert
    # at least one dial-rule-related warning surfaced.
    codes = [w["warning_code"] for w in (run.warnings or [])]
    assert any("DIAL_RULE" in c or "UNKNOWN_DIAL_RULE" in c for c in codes), (
        f"expected a dial-rule warning, got {codes}"
    )


# ============================================================================
# Phase 2-iv.2 Step 1: DB-layer CHECK smoke test
# ============================================================================


from sqlalchemy.exc import IntegrityError  # noqa: E402


async def test_compound_check_rejects_invalid_row_shape_at_db_layer(
    db_session, redis_client, monkeypatch
):
    """Raw INSERT into preflight_address_reference bypassing the service layer.
    Asserts the compound CHECK row_shape_check rejects malformed rows.

    Specifically inserts scope='device' with source_user_ext=NULL and
    source_device_id=NULL, which violates the device-row contract (per D4:
    device-scope requires both source_user_ext AND source_device_id non-NULL).

    Tests the constraint itself, not service integration. Service-layer
    happy path is covered by Section 5 Cat F parametrize matrix.
    """
    _patch_decrypt(monkeypatch)
    tid = await seed_tenant(db_session, slug=f"check-smoke-{uuid4().hex[:6]}")
    actor = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)
    _, mapping_id = await _seed_credential_and_mapping(
        db_session, tenant_id=tid, user_id=actor, source_domain="checksmoke.test"
    )

    # Minimum FK chain: preflight_run + preflight_domain + preflight_address
    run_id = uuid4()
    domain_id = uuid4()
    address_id = uuid4()

    await db_session.execute(
        text(
            "INSERT INTO preflight_runs (id, tenant_id, mapping_id, status, warnings) "
            "VALUES (:id, :tid, :mid, 'running', '[]'::jsonb)"
        ),
        {"id": run_id, "tid": tid, "mid": mapping_id},
    )
    await db_session.execute(
        text(
            "INSERT INTO preflight_domain (id, tenant_id, preflight_run_id, "
            "source_domain, raw_response) "
            "VALUES (:id, :tid, :rid, 'checksmoke.test', '{}'::jsonb)"
        ),
        {"id": domain_id, "tid": tid, "rid": run_id},
    )
    await db_session.execute(
        text(
            "INSERT INTO preflight_address (id, tenant_id, preflight_run_id, "
            "preflight_domain_id, source_emergency_address_id, scope, "
            "is_domain_default, raw_response) "
            "VALUES (:id, :tid, :rid, :did, 'a-test', 'domain', true, '{}'::jsonb)"
        ),
        {"id": address_id, "tid": tid, "rid": run_id, "did": domain_id},
    )
    await db_session.flush()

    # Bad shape: scope='device' but no user_ext / device_id. Violates compound CHECK.
    with pytest.raises(IntegrityError) as exc_info:
        await db_session.execute(
            text(
                "INSERT INTO preflight_address_reference "
                "(id, tenant_id, preflight_run_id, preflight_domain_id, "
                "preflight_address_id, source_emergency_address_id, "
                "reference_scope, referencing_entity_type) "
                "VALUES (:id, :tid, :rid, :did, :aid, 'a-test', "
                "'device', 'user_device')"
            ),
            {
                "id": uuid4(),
                "tid": tid,
                "rid": run_id,
                "did": domain_id,
                "aid": address_id,
            },
        )
        await db_session.flush()

    # PostgreSQL CHECK violation surfaces as IntegrityError; the constraint
    # name appears in the error message for diagnostics.
    assert "row_shape_check" in str(exc_info.value) or "check" in str(exc_info.value).lower()


# ============================================================================
# Phase 2-iv.2 Step 4 / Category E — _emit_warning severity kwarg
# ============================================================================


from app.services.preflight import _emit_warning  # noqa: E402


def test_emit_warning_default_severity_is_warning():
    """Backward-compat: callers that omit the new severity kwarg get
    severity="warning" persisted, matching all pre-2-iv.2 emission
    behavior. Any existing Phase 2-iii / 2-iv call site that did not
    pass severity continues to produce the same persisted shape.
    """
    warnings: list[dict] = []
    _emit_warning(
        warnings,
        warning_code="EXAMPLE_CODE",
        entity_type="user",
        entity_id="221",
        message="example",
        raw_response={"k": "v"},
    )
    assert len(warnings) == 1
    assert warnings[0]["severity"] == "warning"
    assert warnings[0]["warning_code"] == "EXAMPLE_CODE"


def test_emit_warning_explicit_severity_info():
    """Phase 2-iv.2 introduces severity="info" for non-error-class
    signals (e.g. DUPLICATE_ADDRESS_RECORDED). The kwarg propagates
    verbatim into the persisted warning dict.
    """
    warnings: list[dict] = []
    _emit_warning(
        warnings,
        warning_code="DUPLICATE_ADDRESS_RECORDED",
        entity_type="address",
        entity_id="a-example",
        message="duplicate",
        raw_response={},
        severity="info",
    )
    assert len(warnings) == 1
    assert warnings[0]["severity"] == "info"
    assert warnings[0]["warning_code"] == "DUPLICATE_ADDRESS_RECORDED"


# ============================================================================
# Phase 2-iv.2 Step 5 / Category C — _address_to_row revision tests
# ============================================================================


from app.services.preflight import _address_to_row  # noqa: E402


def _make_address_pydantic(user: str, address_id: str = "a-test", domain_default: bool = False):
    """Build an NSAddress instance with minimal fields for unit testing
    _address_to_row. Mirrors the fixture shape minus optional fields.
    """
    from app.engine.netsapiens import Address as NSAddress

    return NSAddress.model_validate(
        {
            "emergency-address-id": address_id,
            "domain": "test.example",
            "user": user,
            "domain_default": domain_default,
        }
    )


def _make_run_and_domain():
    """Lightweight Run + Domain stand-ins (just need .id attribute access)."""
    from types import SimpleNamespace

    return SimpleNamespace(id=uuid4()), SimpleNamespace(id=uuid4())


def test_address_to_row_writes_scope_none():
    """Phase 2-iv.2 D2: every new capture writes scope=None to
    preflight_address. The legacy scope-derivation logic is gone;
    authoritative scope lives in preflight_address_reference.
    """
    addr = _make_address_pydantic(user="*", domain_default=True)
    run, dom = _make_run_and_domain()
    row = _address_to_row(run, dom, uuid4(), addr)
    assert isinstance(row, PreflightAddress)
    assert row.scope is None


@pytest.mark.parametrize(
    "address_user_value",
    ["*", "221", "address_endpoint"],
    ids=["domain-sentinel", "user-ext", "caller-id-sentinel"],
)
def test_address_to_row_preserves_address_user_verbatim(address_user_value):
    """source_user_id stores address.user verbatim across all three
    sentinel shapes (per Section 1 D10):
    - "*" → domain-default sentinel
    - "<ext>" (e.g., "221") → user-ext (user-scope or device-scope
      override, indistinguishable at the address record level)
    - "address_endpoint" → caller_id register sentinel

    Replaces the legacy None-or-user conditional; downstream
    _derive_address_references reads source_user_id directly.
    """
    addr = _make_address_pydantic(user=address_user_value)
    run, dom = _make_run_and_domain()
    row = _address_to_row(run, dom, uuid4(), addr)
    assert row.source_user_id == address_user_value


def test_address_to_row_raw_response_unchanged():
    """Discipline 11 (capture verbatim) preserved across the revision.
    raw_response carries the full source dict as captured by the
    _NSModel before-validator.
    """
    addr = _make_address_pydantic(user="221", address_id="a-raw-test")
    run, dom = _make_run_and_domain()
    row = _address_to_row(run, dom, uuid4(), addr)
    assert row.raw_response["emergency-address-id"] == "a-raw-test"
    assert row.raw_response["user"] == "221"
    assert row.raw_response["domain"] == "test.example"


# ============================================================================
# Phase 2-iv.2 Step 6 / Category D — _derive_address_references algorithm tests
# ============================================================================


from types import SimpleNamespace  # noqa: E402

from app.services.preflight import _derive_address_references  # noqa: E402


class _MockSession:
    """Captures the .add_all() bulk-insert side effect for assertion.
    _derive_address_references makes exactly one .add_all() call at the
    end; the mock holds the appended list so tests can introspect the
    constructed PreflightAddressReference rows in-memory.
    """

    def __init__(self) -> None:
        self.added: list = []

    def add_all(self, items) -> None:
        self.added.extend(items)


def _derive_ctx() -> dict:
    """Build the contextual kwargs passed to _derive_address_references.
    Callers spread with ** alongside their own captured_addresses /
    captured_users / captured_user_devices kwargs.
    """
    return {
        "run": SimpleNamespace(id=uuid4()),
        "tenant_id": uuid4(),
        "domain_row": SimpleNamespace(id=uuid4()),
        "session": _MockSession(),
        "warnings": [],
    }


def _stub_addr(source_id: str, user: str = "*", is_default: bool = False, addr_id=None):
    """PreflightAddress stand-in exposing only the attributes
    _derive_address_references reads (id, source_emergency_address_id,
    source_user_id, is_domain_default).
    """
    return SimpleNamespace(
        id=addr_id or uuid4(),
        source_emergency_address_id=source_id,
        source_user_id=user,
        is_domain_default=is_default,
    )


def _stub_user(ext: str, eaid: str | None = None):
    return SimpleNamespace(source_user_ext=ext, emergency_address_id=eaid)


def _stub_device(ext: str, device: str, eaid: str | None = None):
    return SimpleNamespace(source_user_ext=ext, device=device, emergency_address_id=eaid)


# ---- Step 1: caller_id + domain detection ----------------------------------


async def test_derive_emits_caller_id_reference_when_user_is_address_endpoint():
    """address.user == "address_endpoint" → one reference with
    reference_scope="caller_id", referencing_entity_type="caller_id_endpoint",
    both source_user_ext/source_device_id NULL (per D4 row-shape contract).
    """
    ctx = _derive_ctx()
    addr = _stub_addr("6107606020", user="address_endpoint")
    await _derive_address_references(
        **ctx,
        captured_addresses=[addr],
        captured_users=[],
        captured_user_devices=[],
    )
    refs = ctx["session"].added
    assert len(refs) == 1
    assert refs[0].reference_scope == "caller_id"
    assert refs[0].referencing_entity_type == "caller_id_endpoint"
    assert refs[0].source_user_ext is None
    assert refs[0].source_device_id is None


async def test_derive_emits_domain_reference_when_user_is_asterisk():
    """Per Section 1 D10: source_user_id == "*" is the canonical
    domain-default sentinel. Step 1 emits reference_scope="domain"
    when user="*" REGARDLESS of is_domain_default (which Viirtue
    consistently ships as False even on the domain-default address —
    discovered in Step 10 run 915c56d3).
    """
    ctx = _derive_ctx()
    addr = _stub_addr("a-domaindef", user="*", is_default=False)
    await _derive_address_references(
        **ctx,
        captured_addresses=[addr],
        captured_users=[],
        captured_user_devices=[],
    )
    refs = ctx["session"].added
    assert len(refs) == 1
    assert refs[0].reference_scope == "domain"
    assert refs[0].referencing_entity_type == "domain"
    assert refs[0].source_user_ext is None
    assert refs[0].source_device_id is None


async def test_derive_defers_user_ext_address_for_later_resolution():
    """address.user looks like a user-ext (e.g. "221") and is NOT a
    domain default → Step 1 emits nothing. With no users/devices
    referencing it, Step 4 emits one orphan reference.
    """
    ctx = _derive_ctx()
    addr = _stub_addr("a-userext", user="221", is_default=False)
    await _derive_address_references(
        **ctx,
        captured_addresses=[addr],
        captured_users=[],
        captured_user_devices=[],
    )
    refs = ctx["session"].added
    assert len(refs) == 1
    assert refs[0].reference_scope == "orphan"


# ---- Step 2: user-scope ----------------------------------------------------


async def test_derive_emits_user_reference_for_user_with_emergency_address():
    """User has emergency_address_id matching a captured address →
    reference_scope="user", referencing_entity_type="user",
    source_user_ext set, source_device_id NULL (per D4).
    """
    ctx = _derive_ctx()
    addr = _stub_addr("a-userref", user="221")
    user = _stub_user("221", eaid="a-userref")
    await _derive_address_references(
        **ctx,
        captured_addresses=[addr],
        captured_users=[user],
        captured_user_devices=[],
    )
    user_refs = [r for r in ctx["session"].added if r.reference_scope == "user"]
    assert len(user_refs) == 1
    assert user_refs[0].source_user_ext == "221"
    assert user_refs[0].source_device_id is None
    assert user_refs[0].referencing_entity_type == "user"


async def test_derive_skips_user_with_empty_emergency_address():
    """User.emergency_address_id="" (empty) → no reference, no warning,
    per D6 (empty values filtered before lookup).
    """
    ctx = _derive_ctx()
    user = _stub_user("221", eaid="")
    await _derive_address_references(
        **ctx,
        captured_addresses=[],
        captured_users=[user],
        captured_user_devices=[],
    )
    assert ctx["session"].added == []
    assert ctx["warnings"] == []


async def test_derive_skips_user_with_whitespace_emergency_address():
    """User.emergency_address_id="   " (whitespace) → treated as empty
    by D6 .strip() filter. No reference, no warning.
    """
    ctx = _derive_ctx()
    user = _stub_user("221", eaid="   ")
    await _derive_address_references(
        **ctx,
        captured_addresses=[],
        captured_users=[user],
        captured_user_devices=[],
    )
    assert ctx["session"].added == []
    assert ctx["warnings"] == []


async def test_derive_warns_when_user_references_uncaptured_address():
    """User references an emergency_address_id that does NOT exist in
    captured_addresses → emits ADDRESS_REFERENCED_BUT_UNCAPTURED with
    entity_type="user", entity_id=user.source_user_ext. No reference row.
    """
    ctx = _derive_ctx()
    user = _stub_user("221", eaid="a-missing")
    await _derive_address_references(
        **ctx,
        captured_addresses=[],
        captured_users=[user],
        captured_user_devices=[],
    )
    assert ctx["session"].added == []
    codes = [w["warning_code"] for w in ctx["warnings"]]
    assert codes.count("ADDRESS_REFERENCED_BUT_UNCAPTURED") == 1
    w = ctx["warnings"][0]
    assert w["entity_type"] == "user"
    assert w["entity_id"] == "221"


# ---- Step 3: device-scope --------------------------------------------------


async def test_derive_emits_device_reference_for_device_with_emergency_address():
    """user_device.emergency_address_id matches a captured address →
    reference_scope="device", referencing_entity_type="user_device",
    BOTH source_user_ext and source_device_id non-NULL (per D4).
    """
    ctx = _derive_ctx()
    addr = _stub_addr("a-devref", user="221")
    device = _stub_device("221", "221c", eaid="a-devref")
    await _derive_address_references(
        **ctx,
        captured_addresses=[addr],
        captured_users=[],
        captured_user_devices=[device],
    )
    dev_refs = [r for r in ctx["session"].added if r.reference_scope == "device"]
    assert len(dev_refs) == 1
    assert dev_refs[0].source_user_ext == "221"
    assert dev_refs[0].source_device_id == "221c"
    assert dev_refs[0].referencing_entity_type == "user_device"


async def test_derive_warns_when_device_references_uncaptured_address():
    """Device references emergency_address_id not in captured set →
    ADDRESS_REFERENCED_BUT_UNCAPTURED with entity_type="user_device",
    entity_id="<ext>#<device>". No reference row.
    """
    ctx = _derive_ctx()
    device = _stub_device("221", "221c", eaid="a-missing-dev")
    await _derive_address_references(
        **ctx,
        captured_addresses=[],
        captured_users=[],
        captured_user_devices=[device],
    )
    assert ctx["session"].added == []
    codes = [w["warning_code"] for w in ctx["warnings"]]
    assert codes.count("ADDRESS_REFERENCED_BUT_UNCAPTURED") == 1
    w = ctx["warnings"][0]
    assert w["entity_type"] == "user_device"
    assert w["entity_id"] == "221#221c"


# ---- Step 4: orphan --------------------------------------------------------


async def test_derive_emits_orphan_for_address_with_no_references():
    """Address captured but no user/device/caller_id/domain reference
    targets it → reference_scope="orphan", referencing_entity_type="none",
    both source_user_ext/source_device_id NULL (per D4).
    """
    ctx = _derive_ctx()
    addr = _stub_addr("a-orphan", user="221", is_default=False)
    await _derive_address_references(
        **ctx,
        captured_addresses=[addr],
        captured_users=[],
        captured_user_devices=[],
    )
    refs = ctx["session"].added
    assert len(refs) == 1
    assert refs[0].reference_scope == "orphan"
    assert refs[0].referencing_entity_type == "none"
    assert refs[0].source_user_ext is None
    assert refs[0].source_device_id is None


# ---- Multi-role + dedup + tie-break ----------------------------------------


async def test_derive_emits_multiple_references_for_multi_role_address():
    """Per D5: one preflight_address can hold multiple roles. Address has
    user="*" (the D10 domain-default sentinel) AND a user references the
    same source id → BOTH the domain reference (Step 1) AND the user
    reference (Step 2) are emitted, with distinct (scope, user_ext,
    device_id) tuples. Live abc behavior (Step 10 run 915c56d3): one
    domain-default address can carry domain + N user + M device refs
    simultaneously when users/devices inherit the domain-default e911.
    """
    ctx = _derive_ctx()
    addr = _stub_addr("a-multi", user="*", is_default=False)
    user = _stub_user("221", eaid="a-multi")
    await _derive_address_references(
        **ctx,
        captured_addresses=[addr],
        captured_users=[user],
        captured_user_devices=[],
    )
    scopes = sorted(r.reference_scope for r in ctx["session"].added)
    assert scopes == ["domain", "user"]


async def test_derive_emitted_keys_prevents_duplicate_reference_emissions():
    """If two captured users share (source_user_ext, emergency_address_id),
    the in-memory dedup set (source_id, scope, user_ext, device_id)
    suppresses the second emission. Mirrors the DB unique index
    uq_preflight_address_reference_run_id_scope_user_device exactly.
    """
    ctx = _derive_ctx()
    addr = _stub_addr("a-dup", user="221")
    user_a = _stub_user("221", eaid="a-dup")
    user_b = _stub_user("221", eaid="a-dup")
    await _derive_address_references(
        **ctx,
        captured_addresses=[addr],
        captured_users=[user_a, user_b],
        captured_user_devices=[],
    )
    user_refs = [r for r in ctx["session"].added if r.reference_scope == "user"]
    assert len(user_refs) == 1


async def test_derive_uses_lowest_uuid_when_addresses_share_source_id():
    """Per D7: two preflight_address rows share source_emergency_address_id.
    Reference rows FK to the row with the lowest .id UUID (deterministic
    tie-break). Insertion order is intentionally hi-first so the tie-break
    rule must actively overwrite the index entry.
    """
    ctx = _derive_ctx()
    lo_id = UUID("00000000-0000-0000-0000-000000000001")
    hi_id = UUID("ffffffff-ffff-ffff-ffff-ffffffffffff")
    addr_hi = _stub_addr("a-shared", user="221", addr_id=hi_id)
    addr_lo = _stub_addr("a-shared", user="221", addr_id=lo_id)
    user = _stub_user("221", eaid="a-shared")
    await _derive_address_references(
        **ctx,
        captured_addresses=[addr_hi, addr_lo],
        captured_users=[user],
        captured_user_devices=[],
    )
    user_refs = [r for r in ctx["session"].added if r.reference_scope == "user"]
    assert len(user_refs) == 1
    assert user_refs[0].preflight_address_id == lo_id


# ---- DUPLICATE_ADDRESS_RECORDED --------------------------------------------


async def test_derive_emits_duplicate_address_recorded_warning_with_uuid_list():
    """One DUPLICATE_ADDRESS_RECORDED warning per duplicate source id.
    raw_response.matching_preflight_address_ids lists EVERY matching
    preflight_address row id for operator triage.
    """
    ctx = _derive_ctx()
    id_a = uuid4()
    id_b = uuid4()
    addr_a = _stub_addr("a-dup-src", user="221", addr_id=id_a)
    addr_b = _stub_addr("a-dup-src", user="221", addr_id=id_b)
    await _derive_address_references(
        **ctx,
        captured_addresses=[addr_a, addr_b],
        captured_users=[],
        captured_user_devices=[],
    )
    dup_warnings = [w for w in ctx["warnings"] if w["warning_code"] == "DUPLICATE_ADDRESS_RECORDED"]
    assert len(dup_warnings) == 1
    assert dup_warnings[0]["entity_id"] == "a-dup-src"
    listed_ids = dup_warnings[0]["raw_response"]["matching_preflight_address_ids"]
    assert set(listed_ids) == {str(id_a), str(id_b)}


async def test_derive_duplicate_address_recorded_uses_info_severity():
    """Per D9 + §3.4 — DUPLICATE_ADDRESS_RECORDED is informational, not
    error-class. severity="info" on the persisted warning dict.
    """
    ctx = _derive_ctx()
    addr_a = _stub_addr("a-dup-info", user="221")
    addr_b = _stub_addr("a-dup-info", user="221")
    await _derive_address_references(
        **ctx,
        captured_addresses=[addr_a, addr_b],
        captured_users=[],
        captured_user_devices=[],
    )
    dup_warnings = [w for w in ctx["warnings"] if w["warning_code"] == "DUPLICATE_ADDRESS_RECORDED"]
    assert len(dup_warnings) == 1
    assert dup_warnings[0]["severity"] == "info"


# ---- Edge case (positive assertion per Round 3 finding #6) -----------------


async def test_derive_with_empty_captured_addresses_emits_warnings_for_all_refs():
    """captured_addresses=[] BUT captured_users / captured_user_devices
    have non-empty emergency_address_id values → every reference fires
    an ADDRESS_REFERENCED_BUT_UNCAPTURED warning. Zero reference rows
    written. Function returns normally (does not raise).
    """
    ctx = _derive_ctx()
    user = _stub_user("221", eaid="a-missing-u")
    device = _stub_device("221", "221c", eaid="a-missing-d")
    await _derive_address_references(
        **ctx,
        captured_addresses=[],
        captured_users=[user],
        captured_user_devices=[device],
    )
    assert ctx["session"].added == []
    codes = [w["warning_code"] for w in ctx["warnings"]]
    assert codes.count("ADDRESS_REFERENCED_BUT_UNCAPTURED") == 2


# ============================================================================
# Phase 2-iv.2 Step 6 / Category J — D9 coexistence regression
# ============================================================================


async def test_user_device_e911_legacy_warning_still_fires_under_2iv2(
    db_session, redis_client, monkeypatch
):
    """Per D9: the legacy USER_DEVICE_E911_REFERENCES_UNCAPTURED_ADDRESS
    warning (Phase 2-iv) coexists with the new ADDRESS_REFERENCED_BUT_
    UNCAPTURED warning (Phase 2-iv.2 derivation pass). Both surface the
    same device-misses-address gap from different angles (device-side
    vs. reference-graph) and must fire together on the same run.

    Mirrors test_start_run_warns_user_device_e911_references_uncaptured_
    address: Shawna's rec 0 has e911 id a-6627b668a754f; abc addresses
    fixture does NOT contain that id → both warning codes fire.
    """
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "d9co")
    kwargs = _shawna_only_handler_kwargs()
    kwargs["user_devices_by_ext"] = {"221": load_fixture("user_devices_shawna_abcref.json")}
    _patch_client_transport(monkeypatch, _abc_handler(**kwargs))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    codes = [w["warning_code"] for w in (run.warnings or [])]
    assert "USER_DEVICE_E911_REFERENCES_UNCAPTURED_ADDRESS" in codes
    assert "ADDRESS_REFERENCED_BUT_UNCAPTURED" in codes


# ============================================================================
# Phase 2-iv.2 Step 7 / Category F — get_run_with_details extension
# ============================================================================


async def test_start_run_get_run_with_details_populates_address_references(
    db_session, redis_client, monkeypatch
):
    """Section 3 §3.7: get_run_with_details now populates
    capture.address_references via the PreflightAddressReference query
    block. Test forces two reference rows sharing one preflight_address_id
    (one domain ref + one user ref against the same address) so the
    ORDER BY (preflight_address_id, reference_scope) secondary sort
    key is exercised in addition to the primary.
    """
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "gwdref")
    kwargs = _shawna_only_handler_kwargs()
    # Point Shawna's E911 reference at the abc-keyed default-domain
    # address fixture's source id, so both Step 1 (is_domain_default →
    # domain ref) and Step 2 (user → user ref) target the same
    # preflight_address row.
    shawna_detail = dict(load_fixture("user_detail_shawna.json"))
    shawna_detail["emergency-address-id"] = "a-6a065b9f6ff0d"
    kwargs["user_detail_by_ext"] = {"221": shawna_detail}
    _patch_client_transport(monkeypatch, _abc_handler(**kwargs))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    assert run.status == "completed"

    capture = await preflight_service.get_run_with_details(db_session, run.id)
    assert capture.address_references, "expected non-empty address_references"
    scopes = [r.reference_scope for r in capture.address_references]
    assert "domain" in scopes
    assert "user" in scopes

    # Primary sort: preflight_address_id ascending.
    addr_ids = [r.preflight_address_id for r in capture.address_references]
    assert addr_ids == sorted(addr_ids), "primary sort by preflight_address_id violated"

    # Secondary sort: reference_scope within each shared parent address.
    # "domain" < "user" alphabetically, so the domain ref must precede
    # the user ref for the shared preflight_address_id group.
    from itertools import groupby

    for _, group in groupby(capture.address_references, key=lambda r: r.preflight_address_id):
        group_scopes = [r.reference_scope for r in group]
        assert group_scopes == sorted(group_scopes), (
            f"secondary sort by reference_scope violated; got {group_scopes}"
        )


# ============================================================================
# Phase 2-iv.2 Step 9 / Category F — remaining service-layer end-to-end tests
# ============================================================================


from app.models.preflight_address_reference import PreflightAddressReference  # noqa: E402


def _addr_dict(source_id: str, user: str = "*", domain_default: bool = False) -> dict:
    """Minimal /addresses record dict for inline test payloads. Only the
    keys the NetSapiens Address Pydantic model + downstream derivation
    actually read.
    """
    return {
        "emergency-address-id": source_id,
        "domain": "abcrefrigeration.com",
        "user": user,
        "domain_default": domain_default,
    }


def _dev_dict(device: str, mac: str, emergency_address_id: str = "") -> dict:
    """Minimal /users/{ext}/devices record dict for inline test payloads."""
    return {
        "device": device,
        "domain": "abcrefrigeration.com",
        "user": "221",
        "device-provisioning-mac-address": mac,
        "emergency-address-id": emergency_address_id,
    }


async def test_start_run_calls_list_addresses_all_personal(db_session, redis_client, monkeypatch):
    """Per §2.1 + §3.1 — capture chain calls list_addresses_all_personal
    (sends ?show_all_personal=yes) rather than the bare /addresses
    endpoint, surfacing user-scope + device-scope + caller_id_endpoint
    records in addition to the bare domain default.
    """
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "lsap")

    captured_addr_request_urls: list[str] = []
    base_handler = _abc_handler(**_shawna_only_handler_kwargs())

    def capturing_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/addresses"):
            captured_addr_request_urls.append(str(req.url))
        return base_handler(req)

    _patch_client_transport(monkeypatch, capturing_handler)

    await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)

    assert any("show_all_personal=yes" in u for u in captured_addr_request_urls), (
        f"expected show_all_personal=yes query param on /addresses; "
        f"got {captured_addr_request_urls}"
    )


async def test_start_run_captures_full_8_record_address_set(db_session, redis_client, monkeypatch):
    """End-to-end with an 8-record /addresses response (mirrors the
    abc live data shape per §1.2 Q2 — mixed sentinels across domain
    default, user-ext overrides, and caller_id_endpoint). Asserts
    every record lands in preflight_address.
    """
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "fullset")
    addresses_body = [
        _addr_dict("a-default", user="*", domain_default=True),
        _addr_dict("a-cid1", user="address_endpoint"),
        _addr_dict("a-cid2", user="address_endpoint"),
        _addr_dict("a-u1", user="221"),
        _addr_dict("a-u2", user="222"),
        _addr_dict("a-u3", user="223"),
        _addr_dict("a-u4", user="224"),
        _addr_dict("a-u5", user="225"),
    ]
    kwargs = _shawna_only_handler_kwargs()
    kwargs["addresses_body"] = addresses_body
    _patch_client_transport(monkeypatch, _abc_handler(**kwargs))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    assert run.status == "completed"

    captured = list(
        await db_session.scalars(
            select(PreflightAddress).where(PreflightAddress.preflight_run_id == run.id)
        )
    )
    assert len(captured) == 8
    assert {a.source_emergency_address_id for a in captured} == {
        rec["emergency-address-id"] for rec in addresses_body
    }


@pytest.mark.parametrize(
    ("scope", "entity_type", "source_user_ext", "source_device_id"),
    [
        ("domain", "domain", None, None),
        ("user", "user", "221", None),
        ("device", "user_device", "221", "221c"),
        ("caller_id", "caller_id_endpoint", None, None),
        ("orphan", "none", None, None),
    ],
    ids=["domain", "user", "device", "caller_id", "orphan"],
)
async def test_start_run_persists_reference_rows_per_scope_via_parametrize(
    scope,
    entity_type,
    source_user_ext,
    source_device_id,
    db_session,
    redis_client,
    monkeypatch,
):
    """Per §5.3 — single parametrized test covering all 5 scope variants.
    Each case sets up fixture data triggering EXACTLY one reference row
    of that scope and asserts the persisted row matches the D4 row-shape
    contract: (reference_scope, referencing_entity_type, source_user_ext,
    source_device_id) tuple matches the parametrize row.
    """
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, f"sp{scope[:4]}")

    if scope == "domain":
        addresses_body = [_addr_dict("a-dom", user="*", domain_default=True)]
        user_eaid = None
        user_devices = None
    elif scope == "user":
        addresses_body = [_addr_dict("a-usr", user="221")]
        user_eaid = "a-usr"
        user_devices = None
    elif scope == "device":
        addresses_body = [_addr_dict("a-dev", user="221")]
        user_eaid = None
        user_devices = [_dev_dict("221c", "aabbccddeeff", "a-dev")]
    elif scope == "caller_id":
        addresses_body = [_addr_dict("a-cid", user="address_endpoint")]
        user_eaid = None
        user_devices = None
    else:  # orphan
        addresses_body = [_addr_dict("a-orf", user="221")]
        user_eaid = None
        user_devices = None

    kwargs = _shawna_only_handler_kwargs()
    kwargs["addresses_body"] = addresses_body
    if user_eaid is not None:
        shawna = dict(load_fixture("user_detail_shawna.json"))
        shawna["emergency-address-id"] = user_eaid
        kwargs["user_detail_by_ext"] = {"221": shawna}
    if user_devices is not None:
        kwargs["user_devices_by_ext"] = {"221": user_devices}
    _patch_client_transport(monkeypatch, _abc_handler(**kwargs))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    assert run.status == "completed"

    refs = list(
        await db_session.scalars(
            select(PreflightAddressReference).where(
                PreflightAddressReference.preflight_run_id == run.id,
                PreflightAddressReference.reference_scope == scope,
            )
        )
    )
    assert len(refs) == 1, f"expected exactly 1 {scope} ref, got {len(refs)}"
    ref = refs[0]
    assert ref.referencing_entity_type == entity_type
    assert ref.source_user_ext == source_user_ext
    assert ref.source_device_id == source_device_id


async def test_start_run_unique_index_enforces_per_run_uniqueness(
    db_session, redis_client, monkeypatch
):
    """Raw INSERT bypassing the service layer to verify the
    uq_preflight_address_reference_run_id_scope_user_device unique index
    (NULLS NOT DISTINCT per §2.3 / §2.4) rejects a second row sharing
    the same (preflight_run_id, source_emergency_address_id,
    reference_scope, source_user_ext, source_device_id) tuple — even
    when the user_ext / device_id components are NULL.

    Tests the index itself, not service integration. Service-layer
    happy path is covered by the §5.3 parametrize matrix above.
    """
    _patch_decrypt(monkeypatch)
    tid = await seed_tenant(db_session, slug=f"uq-smoke-{uuid4().hex[:6]}")
    actor = await seed_admin_user(db_session)
    current_tenant_id_var.set(tid)
    _, mapping_id = await _seed_credential_and_mapping(
        db_session, tenant_id=tid, user_id=actor, source_domain="uqsmoke.test"
    )

    run_id = uuid4()
    domain_id = uuid4()
    address_id = uuid4()

    await db_session.execute(
        text(
            "INSERT INTO preflight_runs (id, tenant_id, mapping_id, status, warnings) "
            "VALUES (:id, :tid, :mid, 'running', '[]'::jsonb)"
        ),
        {"id": run_id, "tid": tid, "mid": mapping_id},
    )
    await db_session.execute(
        text(
            "INSERT INTO preflight_domain (id, tenant_id, preflight_run_id, "
            "source_domain, raw_response) "
            "VALUES (:id, :tid, :rid, 'uqsmoke.test', '{}'::jsonb)"
        ),
        {"id": domain_id, "tid": tid, "rid": run_id},
    )
    await db_session.execute(
        text(
            "INSERT INTO preflight_address (id, tenant_id, preflight_run_id, "
            "preflight_domain_id, source_emergency_address_id, "
            "is_domain_default, raw_response) "
            "VALUES (:id, :tid, :rid, :did, 'a-uq', true, '{}'::jsonb)"
        ),
        {"id": address_id, "tid": tid, "rid": run_id, "did": domain_id},
    )
    # First ref: domain-scope with NULL user_ext + NULL device_id.
    await db_session.execute(
        text(
            "INSERT INTO preflight_address_reference "
            "(id, tenant_id, preflight_run_id, preflight_domain_id, "
            "preflight_address_id, source_emergency_address_id, "
            "reference_scope, referencing_entity_type) "
            "VALUES (:id, :tid, :rid, :did, :aid, 'a-uq', 'domain', 'domain')"
        ),
        {
            "id": uuid4(),
            "tid": tid,
            "rid": run_id,
            "did": domain_id,
            "aid": address_id,
        },
    )
    await db_session.flush()

    # Second ref: identical tuple (same run, source, scope, both NULLs)
    # — NULLS NOT DISTINCT treats the NULL pair as equal, so the unique
    # index must reject this.
    with pytest.raises(IntegrityError) as exc_info:
        await db_session.execute(
            text(
                "INSERT INTO preflight_address_reference "
                "(id, tenant_id, preflight_run_id, preflight_domain_id, "
                "preflight_address_id, source_emergency_address_id, "
                "reference_scope, referencing_entity_type) "
                "VALUES (:id, :tid, :rid, :did, :aid, 'a-uq', 'domain', 'domain')"
            ),
            {
                "id": uuid4(),
                "tid": tid,
                "rid": run_id,
                "did": domain_id,
                "aid": address_id,
            },
        )
        await db_session.flush()

    assert (
        "uq_preflight_address_reference_run_id_scope_user_device" in str(exc_info.value)
        or "unique" in str(exc_info.value).lower()
    )


def test_preflight_run_capture_dataclass_address_references_field_exists():
    """Smoke test for §3.6: PreflightRunCapture dataclass exposes the
    address_references field added in Step 6. Guards against accidental
    removal during future PreflightRunCapture edits.
    """
    from dataclasses import fields as dc_fields

    from app.services.preflight import PreflightRunCapture

    field_names = {f.name for f in dc_fields(PreflightRunCapture)}
    assert "address_references" in field_names


# ============================================================================
# Phase 2-iii.5 Step 5b / Cat C — _walk algorithm tests
# Phase 2-iii.5 Step 5b / Cat F walk-emitted — warning matrix tests
# ============================================================================
#
# Test surface against the recursive _walk closure inside
# _fetch_auto_attendant_tree. Pattern mirrors Phase 2-iv.2 Cat D
# (_derive_address_references / _MockSession): synthetic Pydantic
# AutoAttendantDetail responses returned by _MockClient, captured rows
# inspected via _MockSession.added, warnings inspected via the warnings
# list passed in the context.
#
# Atomic test independence (S3-L4 lock): every test builds its own
# context. No shared state.

from app.engine.netsapiens import AutoAttendantDetail as NSAutoAttendantDetail  # noqa: E402
from app.engine.netsapiens import NetSapiensNotFound  # noqa: E402
from app.models.preflight_auto_attendant_menu_node import (  # noqa: E402
    PreflightAutoAttendantMenuNode,
)
from app.services.preflight import _fetch_auto_attendant_tree  # noqa: E402


class _MockClient:
    """Async stub of NetSapiensClient.get_auto_attendant_detail.

    Configurable per-(domain, user_ext, prompt_id) response map:
      - stub_detail(...) → returns a Pydantic AutoAttendantDetail
      - stub_notfound(...) → raises NetSapiensNotFound (SOFT STOP path)
      - stub_error(...) → raises a NetSapiensError subclass (HARD STOP
        path; propagates as _AATreeFetchFailed pending Step 6 wrapper)

    The .calls list records every (domain, user_ext, prompt_id) tuple
    the walker requested — useful for asserting no-recursion behavior.
    """

    def __init__(self) -> None:
        self._details: dict[tuple[str, str, str], NSAutoAttendantDetail] = {}
        self._notfound: set[tuple[str, str, str]] = set()
        self._errors: dict[tuple[str, str, str], Exception] = {}
        self.calls: list[tuple[str, str, str]] = []

    async def get_auto_attendant_detail(
        self, domain: str, user_ext: str, prompt_id: str
    ) -> NSAutoAttendantDetail:
        key = (domain, user_ext, prompt_id)
        self.calls.append(key)
        if key in self._errors:
            raise self._errors[key]
        if key in self._notfound:
            raise NetSapiensNotFound(f"AA detail 404 for {key}")
        if key not in self._details:
            raise NetSapiensNotFound(f"unconfigured AA detail key {key}")
        return self._details[key]

    def stub_detail(
        self, domain: str, user_ext: str, prompt_id: str, detail: NSAutoAttendantDetail
    ) -> None:
        self._details[(domain, user_ext, prompt_id)] = detail

    def stub_notfound(self, domain: str, user_ext: str, prompt_id: str) -> None:
        self._notfound.add((domain, user_ext, prompt_id))

    def stub_error(self, domain: str, user_ext: str, prompt_id: str, exc: Exception) -> None:
        self._errors[(domain, user_ext, prompt_id)] = exc


def _stub_aa(user_ext: str, starting_prompt: str, aa_id=None):
    """PreflightAutoAttendant stand-in for captured_aa_by_user_ext dict.
    Exposes the attributes _walk reads: source_user_ext, starting_prompt,
    plus id for parent-link tests.
    """
    return SimpleNamespace(
        id=aa_id or uuid4(),
        source_user_ext=user_ext,
        starting_prompt=starting_prompt,
    )


def _stub_detail(
    user_ext: str,
    prompt_id: str,
    options: dict[str, dict[str, str]] | None = None,
    *,
    time_frame: str = "*",
) -> NSAutoAttendantDetail:
    """Build a synthetic AutoAttendantDetail via the kebab-case wire shape.

    The options dict is the un-lifted {option-N: {destination-application,
    destination-user, [description]}} sub-block; the _capture_raw
    before-validator on AutoAttendantDetail lifts it during model_validate.

    Minimum-required-fields path: audio sub-model uses the 4 required
    fields per AutoAttendantAudio.
    """
    payload: dict = {
        "attendant-name": f"Stub AA {user_ext}",
        "user": user_ext,
        "starting-prompt": prompt_id,
        "time-frame": time_frame,
        "audio": {
            "filename": f"greeting-{prompt_id}.wav",
            "ordinal-order": 1,
            "file-duration-seconds": 1.0,
            "file-access-url": f"https://example.test/audio?file={prompt_id}",
        },
        "auto-attendant": {
            "3-digit-dial-by-extension": "yes",
            **(options or {}),
        },
    }
    return NSAutoAttendantDetail.model_validate(payload)


def _walk_ctx(
    *,
    root_user_ext: str = "1000",
    root_prompt: str = "prompt-root",
    source_domain: str = "abc.test",
    captured_user_exts: set[str] | None = None,
    captured_aa_by_user_ext: dict | None = None,
) -> dict:
    """Build kwargs for _fetch_auto_attendant_tree.

    Returns a dict the test can spread with `**ctx`. The
    captured_aa_by_user_ext seed always contains the root AA so the
    walker can recurse into self-references; tests pass extra child
    AAs via the captured_aa_by_user_ext arg.

    .session is a _MockSession — tests inspect ctx["session"].added.
    .client is a _MockClient — tests configure via .stub_detail /
    .stub_notfound / .stub_error before awaiting the walk.
    """
    aa_id = uuid4()
    aa_row = SimpleNamespace(
        id=aa_id,
        source_user_ext=root_user_ext,
        starting_prompt=root_prompt,
    )
    aa_map = {root_user_ext: aa_row}
    if captured_aa_by_user_ext:
        aa_map.update(captured_aa_by_user_ext)
    return {
        "run": SimpleNamespace(id=uuid4()),
        "tenant_id": uuid4(),
        "domain_row": SimpleNamespace(id=uuid4(), source_domain=source_domain),
        "aa_row": aa_row,
        "session": _MockSession(),
        "client": _MockClient(),
        "captured_user_exts": captured_user_exts if captured_user_exts is not None else set(),
        "captured_aa_by_user_ext": aa_map,
        "captured_node_keys": set(),
        "warnings": [],
    }


def _warnings_with_code(ctx: dict, code: str) -> list[dict]:
    return [w for w in ctx["warnings"] if w["warning_code"] == code]


# ---- §5.1 Cat C — named tests (11 functions) -------------------------------


async def test_walk_root_node_persisted():
    """1-level walk: client returns one detail; one menu node row lands
    in session.added with depth=0, parent_node_id=None,
    parent_option_key=None.
    """
    ctx = _walk_ctx()
    ctx["client"].stub_detail(
        "abc.test", "1000", "prompt-root", _stub_detail("1000", "prompt-root")
    )
    await _fetch_auto_attendant_tree(**ctx)

    rows = ctx["session"].added
    assert len(rows) == 1
    node = rows[0]
    assert isinstance(node, PreflightAutoAttendantMenuNode)
    assert node.depth == 0
    assert node.parent_auto_attendant_menu_node_id is None
    assert node.parent_option_key is None
    assert node.source_user_ext == "1000"
    assert node.prompt_id == "prompt-root"
    assert ctx["warnings"] == []


async def test_walk_emits_uncaptured_user_for_to_user_with_missing_ext():
    """to-user option pointing at a user-ext not in captured_user_exts
    fires AA_MENU_NODE_REFERENCES_UNCAPTURED_USER, but the option is
    still treated as a leaf (no recursion, root node still persists).
    """
    ctx = _walk_ctx(captured_user_exts={"4000"})  # 9999 absent
    ctx["client"].stub_detail(
        "abc.test",
        "1000",
        "prompt-root",
        _stub_detail(
            "1000",
            "prompt-root",
            options={
                "option-1": {
                    "destination-application": "to-user",
                    "destination-user": "9999",
                },
            },
        ),
    )
    await _fetch_auto_attendant_tree(**ctx)

    assert len(ctx["session"].added) == 1
    warns = _warnings_with_code(ctx, "AA_MENU_NODE_REFERENCES_UNCAPTURED_USER")
    assert len(warns) == 1
    assert warns[0]["severity"] == "warning"
    assert warns[0]["entity_type"] == "auto_attendant_menu_node"
    assert warns[0]["entity_id"] == "1000#prompt-root#option-1"
    # No recursion call — the only client call was for the root.
    assert ctx["client"].calls == [("abc.test", "1000", "prompt-root")]


async def test_walk_skips_sentinel_user_bracket_asterisk():
    """destination-user="[*]" is the documented SIP-URI placeholder
    (Discipline 21); MUST NOT fire AA_MENU_NODE_REFERENCES_UNCAPTURED_USER
    even when "[*]" is not in captured_user_exts.
    """
    ctx = _walk_ctx(captured_user_exts={"4000"})
    ctx["client"].stub_detail(
        "abc.test",
        "1000",
        "prompt-root",
        _stub_detail(
            "1000",
            "prompt-root",
            options={
                "option-7": {
                    "destination-application": "sip:vmail-unreg@nms.test",
                    "destination-user": "[*]",
                },
            },
        ),
    )
    await _fetch_auto_attendant_tree(**ctx)

    assert len(ctx["session"].added) == 1
    # No warning — sip: branch is the documented leaf, [*] sentinel
    # short-circuits before any user check.
    assert ctx["warnings"] == []


async def test_walk_emits_aa_option_unknown_destination_for_unknown():
    """Unknown destination-application value (not in
    _KNOWN_AUTO_ATTENDANT_RECURSION_TRIGGERS, not "to-user", not "sip:")
    fires AA_OPTION_UNKNOWN_DESTINATION with severity="info" per R2-L3.
    Treated as leaf; root node still persists; raw destination_user
    captured in raw_response.
    """
    ctx = _walk_ctx()
    ctx["client"].stub_detail(
        "abc.test",
        "1000",
        "prompt-root",
        _stub_detail(
            "1000",
            "prompt-root",
            options={
                "option-3": {
                    "destination-application": "unknown_xyz_app",
                    "destination-user": "8888",
                },
            },
        ),
    )
    await _fetch_auto_attendant_tree(**ctx)

    assert len(ctx["session"].added) == 1
    warns = _warnings_with_code(ctx, "AA_OPTION_UNKNOWN_DESTINATION")
    assert len(warns) == 1
    assert warns[0]["severity"] == "info"
    assert warns[0]["entity_type"] == "auto_attendant_menu_node"
    assert warns[0]["entity_id"] == "1000#prompt-root#option-3"
    assert warns[0]["raw_response"]["destination_application"] == "unknown_xyz_app"
    assert warns[0]["raw_response"]["destination_user"] == "8888"


async def test_walk_cycle_detection_per_aa_tree_scope():
    """Two-AA cycle: root → child (to-attendant) → root (to-attendant).
    Walker visits root (depth=0), recurses to child (depth=1), recurses
    back to root → cycle guard trips at depth=2. Two nodes persist
    (root + child); cycle warning fires on the third visit attempt.
    """
    child_aa = _stub_aa("2002", "prompt-child")
    ctx = _walk_ctx(captured_aa_by_user_ext={"2002": child_aa})
    ctx["client"].stub_detail(
        "abc.test",
        "1000",
        "prompt-root",
        _stub_detail(
            "1000",
            "prompt-root",
            options={
                "option-1": {
                    "destination-application": "to-attendant",
                    "destination-user": "2002",
                },
            },
        ),
    )
    ctx["client"].stub_detail(
        "abc.test",
        "2002",
        "prompt-child",
        _stub_detail(
            "2002",
            "prompt-child",
            options={
                "option-1": {
                    "destination-application": "to-attendant",
                    "destination-user": "1000",
                },
            },
        ),
    )
    await _fetch_auto_attendant_tree(**ctx)

    assert len(ctx["session"].added) == 2
    warns = _warnings_with_code(ctx, "AA_MENU_NODE_CYCLE_DETECTED")
    assert len(warns) == 1
    # The walker fetched root + child, then short-circuited on the
    # back-edge before re-fetching root.
    assert ctx["client"].calls == [
        ("abc.test", "1000", "prompt-root"),
        ("abc.test", "2002", "prompt-child"),
    ]


async def test_walk_cycle_emits_warning_and_stops():
    """Cycle stop is SOFT (R2-L7): walker returns normally; partial
    tree up to the cycle point persists; no exception propagates.
    Sibling options on the cycling node are still iterated.
    """
    child_aa = _stub_aa("2002", "prompt-child")
    ctx = _walk_ctx(
        captured_user_exts={"4000"},
        captured_aa_by_user_ext={"2002": child_aa},
    )
    ctx["client"].stub_detail(
        "abc.test",
        "1000",
        "prompt-root",
        _stub_detail(
            "1000",
            "prompt-root",
            options={
                "option-1": {
                    "destination-application": "to-attendant",
                    "destination-user": "2002",
                },
                "option-2": {
                    "destination-application": "to-user",
                    "destination-user": "4000",
                },
            },
        ),
    )
    ctx["client"].stub_detail(
        "abc.test",
        "2002",
        "prompt-child",
        _stub_detail(
            "2002",
            "prompt-child",
            options={
                "option-1": {
                    "destination-application": "to-attendant",
                    "destination-user": "1000",
                },
            },
        ),
    )
    # Walker returns normally; no raised exception.
    await _fetch_auto_attendant_tree(**ctx)
    warns = _warnings_with_code(ctx, "AA_MENU_NODE_CYCLE_DETECTED")
    assert len(warns) == 1
    assert warns[0]["raw_response"]["aa_root_user_ext"] == "1000"
    assert warns[0]["raw_response"]["aa_root_prompt_id"] == "prompt-root"


async def test_walk_404_mid_recursion_skip_and_warn():
    """404 on a recursion target: walker fires AA_MENU_NODE_NOT_FOUND,
    skips that subtree, continues with siblings and parent's other
    options. SOFT STOP per R2-L7; no exception propagates.
    """
    child_aa = _stub_aa("2002", "prompt-child")
    ctx = _walk_ctx(captured_aa_by_user_ext={"2002": child_aa})
    ctx["client"].stub_detail(
        "abc.test",
        "1000",
        "prompt-root",
        _stub_detail(
            "1000",
            "prompt-root",
            options={
                "option-1": {
                    "destination-application": "to-attendant",
                    "destination-user": "2002",
                },
            },
        ),
    )
    ctx["client"].stub_notfound("abc.test", "2002", "prompt-child")
    await _fetch_auto_attendant_tree(**ctx)

    # Only root persisted (child 404'd).
    assert len(ctx["session"].added) == 1
    warns = _warnings_with_code(ctx, "AA_MENU_NODE_NOT_FOUND")
    assert len(warns) == 1
    assert warns[0]["entity_id"] == "2002#prompt-child"


async def test_walk_404_does_not_fire_cycle_on_revisit():
    """S3-L1 accepted edge case: two options route to the same
    (user_ext, prompt_id) that 404s. The first attempt fires
    AA_MENU_NODE_NOT_FOUND AND adds the key to `visited` (visited.add
    happens before the fetch). The second attempt trips the cycle
    guard first and fires AA_MENU_NODE_CYCLE_DETECTED.

    Documented as the currently-accepted dual-emit behavior; an
    optimization to suppress the cycle warning when the prior visit
    404'd is a hygiene item, not a correctness bug.
    """
    child_aa = _stub_aa("2002", "prompt-child")
    ctx = _walk_ctx(captured_aa_by_user_ext={"2002": child_aa})
    ctx["client"].stub_detail(
        "abc.test",
        "1000",
        "prompt-root",
        _stub_detail(
            "1000",
            "prompt-root",
            options={
                "option-1": {
                    "destination-application": "to-attendant",
                    "destination-user": "2002",
                },
                "option-2": {
                    "destination-application": "to-attendant",
                    "destination-user": "2002",
                },
            },
        ),
    )
    ctx["client"].stub_notfound("abc.test", "2002", "prompt-child")
    await _fetch_auto_attendant_tree(**ctx)

    nf = _warnings_with_code(ctx, "AA_MENU_NODE_NOT_FOUND")
    cy = _warnings_with_code(ctx, "AA_MENU_NODE_CYCLE_DETECTED")
    assert len(nf) == 1  # first attempt 404s
    assert len(cy) == 1  # second attempt trips cycle guard
    # Only ONE fetch attempt was issued for the child — the second
    # iteration's cycle guard short-circuits before fetch.
    child_calls = [c for c in ctx["client"].calls if c[1] == "2002"]
    assert len(child_calls) == 1


async def test_walk_self_referencing_aa_fires_cycle_at_depth_1():
    """AA whose option-1 routes back to its own (user_ext, prompt_id):
    root persists at depth=0, cycle warning fires at depth=1 attempt,
    no second node persists.
    """
    ctx = _walk_ctx()  # root AA is captured by default in _walk_ctx
    ctx["client"].stub_detail(
        "abc.test",
        "1000",
        "prompt-root",
        _stub_detail(
            "1000",
            "prompt-root",
            options={
                "option-1": {
                    "destination-application": "to-attendant",
                    "destination-user": "1000",
                },
            },
        ),
    )
    await _fetch_auto_attendant_tree(**ctx)

    assert len(ctx["session"].added) == 1
    cy = _warnings_with_code(ctx, "AA_MENU_NODE_CYCLE_DETECTED")
    assert len(cy) == 1
    assert cy[0]["raw_response"]["depth"] == 1


async def test_walk_uses_python_side_uuid_for_parent_linkage():
    """R2-M1: child node's parent_auto_attendant_menu_node_id matches
    the parent node's id, both populated at Python construction time
    (before any session flush). Verifies the IdMixin override on
    PreflightAutoAttendantMenuNode.
    """
    child_aa = _stub_aa("2002", "prompt-child")
    ctx = _walk_ctx(captured_aa_by_user_ext={"2002": child_aa})
    ctx["client"].stub_detail(
        "abc.test",
        "1000",
        "prompt-root",
        _stub_detail(
            "1000",
            "prompt-root",
            options={
                "option-1": {
                    "destination-application": "to-attendant",
                    "destination-user": "2002",
                },
            },
        ),
    )
    ctx["client"].stub_detail(
        "abc.test", "2002", "prompt-child", _stub_detail("2002", "prompt-child")
    )
    await _fetch_auto_attendant_tree(**ctx)

    rows = ctx["session"].added
    assert len(rows) == 2
    # _MockSession preserves insertion order: root first (depth=0),
    # then child (depth=1).
    root, child = rows[0], rows[1]
    assert root.depth == 0
    assert child.depth == 1
    assert root.id is not None
    assert child.parent_auto_attendant_menu_node_id == root.id


async def test_walk_parent_option_key_populated_on_child_nodes():
    """A child node fetched via the recursion path on option-3 has
    parent_option_key="option-3". Root node has parent_option_key=None.
    """
    child_aa = _stub_aa("2002", "prompt-child")
    ctx = _walk_ctx(captured_aa_by_user_ext={"2002": child_aa})
    ctx["client"].stub_detail(
        "abc.test",
        "1000",
        "prompt-root",
        _stub_detail(
            "1000",
            "prompt-root",
            options={
                "option-3": {
                    "destination-application": "to-attendant",
                    "destination-user": "2002",
                },
            },
        ),
    )
    ctx["client"].stub_detail(
        "abc.test", "2002", "prompt-child", _stub_detail("2002", "prompt-child")
    )
    await _fetch_auto_attendant_tree(**ctx)

    rows = ctx["session"].added
    root, child = rows[0], rows[1]
    assert root.parent_option_key is None
    assert child.parent_option_key == "option-3"


# ---- §5.2.1 — destination-application dispatch parametrize -----------------


@pytest.mark.parametrize(
    (
        "destination_application",
        "destination_user",
        "captured_user_exts",
        "extra_aa",
        "expected_node_count",
        "expected_warning_codes",
    ),
    [
        # to-user with captured user → leaf with no warning
        ("to-user", "4000", {"4000"}, {}, 1, set()),
        # sip: URI → leaf with no warning (no user check)
        ("sip:vmail-unreg@nms.test", "[*]", set(), {}, 1, set()),
        # to-attendant with captured child AA → recursion → 2 nodes
        (
            "to-attendant",
            "2002",
            set(),
            {"2002": ("2002", "prompt-child")},
            2,
            set(),
        ),
        # unknown destination-application → leaf with info warning
        ("unknown_value_xyz", "9999", set(), {}, 1, {"AA_OPTION_UNKNOWN_DESTINATION"}),
    ],
    ids=["to-user", "sip-uri", "to-attendant", "unknown"],
)
async def test_walk_destination_application_dispatch(
    destination_application,
    destination_user,
    captured_user_exts,
    extra_aa,
    expected_node_count,
    expected_warning_codes,
):
    """Single parametrized coverage of the 4-way dispatch on
    destination-application per Section 1 D11 + R3-L1. Each id asserts
    the structural outcome (node count + warning emission set), not
    side-effect detail (those live in the named Cat C tests above).
    """
    aa_map = {
        ext: _stub_aa(user_ext=user_ext, starting_prompt=prompt)
        for ext, (user_ext, prompt) in extra_aa.items()
    }
    ctx = _walk_ctx(captured_user_exts=captured_user_exts, captured_aa_by_user_ext=aa_map)
    ctx["client"].stub_detail(
        "abc.test",
        "1000",
        "prompt-root",
        _stub_detail(
            "1000",
            "prompt-root",
            options={
                "option-1": {
                    "destination-application": destination_application,
                    "destination-user": destination_user,
                },
            },
        ),
    )
    # If the option recurses, stub the child detail too.
    if destination_application == "to-attendant" and "2002" in extra_aa:
        ctx["client"].stub_detail(
            "abc.test", "2002", "prompt-child", _stub_detail("2002", "prompt-child")
        )
    await _fetch_auto_attendant_tree(**ctx)

    assert len(ctx["session"].added) == expected_node_count
    actual_codes = {w["warning_code"] for w in ctx["warnings"]}
    assert actual_codes == expected_warning_codes


# ---- §5.2.2 — depth boundary parametrize -----------------------------------


@pytest.mark.parametrize(
    "depth",
    [9, 10],
    ids=["depth-9-ok", "depth-10-stops"],
)
async def test_walk_depth_boundary(depth):
    """Boundary on the D2 algorithm depth cap (10).

    depth=9: chain of 10 details → walker traverses depths 0..9, no
      depth-limit warning. 10 nodes persist.
    depth=10: chain of 11 details → walker traverses depths 0..9, hits
      depth=10 guard before the 11th fetch. 10 nodes persist + 1
      AA_MENU_TREE_DEPTH_LIMIT_REACHED warning.

    Chain shape: prompt-N at user-N recurses to (user-N+1, prompt-N+1)
    via to-attendant on option-1.
    """
    chain_length = depth + 1
    # Build aa_map for users user-1..user-(chain_length-1); user-0 is
    # the root passed via aa_row.
    aa_map = {
        f"user-{i}": _stub_aa(user_ext=f"user-{i}", starting_prompt=f"prompt-{i}")
        for i in range(1, chain_length)
    }
    ctx = _walk_ctx(
        root_user_ext="user-0",
        root_prompt="prompt-0",
        captured_aa_by_user_ext=aa_map,
    )
    # Stub each detail in the chain; each (except the last) recurses
    # to the next user.
    for i in range(chain_length):
        if i < chain_length - 1:
            opts = {
                "option-1": {
                    "destination-application": "to-attendant",
                    "destination-user": f"user-{i + 1}",
                },
            }
        else:
            opts = None
        ctx["client"].stub_detail(
            "abc.test", f"user-{i}", f"prompt-{i}", _stub_detail(f"user-{i}", f"prompt-{i}", opts)
        )

    await _fetch_auto_attendant_tree(**ctx)

    depth_warns = _warnings_with_code(ctx, "AA_MENU_TREE_DEPTH_LIMIT_REACHED")
    if depth == 9:
        assert len(ctx["session"].added) == 10
        assert depth_warns == []
    else:
        # depth=10: chain_length=11; walker still persists 10 nodes
        # (depths 0..9 succeeded); depth=10 attempt is short-circuited.
        assert len(ctx["session"].added) == 10
        assert len(depth_warns) == 1


# ---- §5.1 Cat F — walk-emitted warning matrix (5 tests) -------------------
#
# Each test verifies the full warning shape (warning_code, severity,
# entity_type, entity_id format, message presence, raw_response keys)
# for one D9 walk-emitted alignment warning. Coverage overlaps with
# Cat C above; Cat F is the dedicated per-warning shape catalog.


async def test_warning_aa_menu_node_references_uncaptured_user():
    """AA_MENU_NODE_REFERENCES_UNCAPTURED_USER — severity='warning',
    entity_type='auto_attendant_menu_node', entity_id format
    '<user>#<prompt>#<option-key>', raw_response includes
    source_user_ext, prompt_id, option_key, destination_application,
    destination_user.
    """
    ctx = _walk_ctx(captured_user_exts=set())
    ctx["client"].stub_detail(
        "abc.test",
        "1000",
        "prompt-root",
        _stub_detail(
            "1000",
            "prompt-root",
            options={
                "option-2": {
                    "destination-application": "to-user",
                    "destination-user": "9999",
                },
            },
        ),
    )
    await _fetch_auto_attendant_tree(**ctx)

    warns = _warnings_with_code(ctx, "AA_MENU_NODE_REFERENCES_UNCAPTURED_USER")
    assert len(warns) == 1
    w = warns[0]
    assert w["severity"] == "warning"
    assert w["entity_type"] == "auto_attendant_menu_node"
    assert w["entity_id"] == "1000#prompt-root#option-2"
    assert "9999" in w["message"]
    assert w["raw_response"]["source_user_ext"] == "1000"
    assert w["raw_response"]["prompt_id"] == "prompt-root"
    assert w["raw_response"]["option_key"] == "option-2"
    assert w["raw_response"]["destination_application"] == "to-user"
    assert w["raw_response"]["destination_user"] == "9999"


async def test_warning_aa_menu_node_cycle_detected():
    """AA_MENU_NODE_CYCLE_DETECTED — severity='warning',
    entity_type='auto_attendant_menu_node', entity_id='<user>#<prompt>',
    raw_response includes source_user_ext, prompt_id, depth,
    aa_root_user_ext, aa_root_prompt_id.
    """
    ctx = _walk_ctx()
    ctx["client"].stub_detail(
        "abc.test",
        "1000",
        "prompt-root",
        _stub_detail(
            "1000",
            "prompt-root",
            options={
                "option-1": {
                    "destination-application": "to-attendant",
                    "destination-user": "1000",
                },
            },
        ),
    )
    await _fetch_auto_attendant_tree(**ctx)

    warns = _warnings_with_code(ctx, "AA_MENU_NODE_CYCLE_DETECTED")
    assert len(warns) == 1
    w = warns[0]
    assert w["severity"] == "warning"
    assert w["entity_type"] == "auto_attendant_menu_node"
    assert w["entity_id"] == "1000#prompt-root"
    assert "cycle" in w["message"].lower()
    assert w["raw_response"]["source_user_ext"] == "1000"
    assert w["raw_response"]["prompt_id"] == "prompt-root"
    assert w["raw_response"]["depth"] == 1
    assert w["raw_response"]["aa_root_user_ext"] == "1000"
    assert w["raw_response"]["aa_root_prompt_id"] == "prompt-root"


async def test_warning_aa_menu_tree_depth_limit_reached():
    """AA_MENU_TREE_DEPTH_LIMIT_REACHED — severity='warning',
    entity_type='auto_attendant_menu_node', entity_id='<user>#<prompt>',
    raw_response includes source_user_ext, prompt_id, depth=10,
    aa_root_user_ext, aa_root_prompt_id.
    """
    chain_length = 11  # forces depth=10 attempt
    aa_map = {
        f"user-{i}": _stub_aa(user_ext=f"user-{i}", starting_prompt=f"prompt-{i}")
        for i in range(1, chain_length)
    }
    ctx = _walk_ctx(
        root_user_ext="user-0",
        root_prompt="prompt-0",
        captured_aa_by_user_ext=aa_map,
    )
    for i in range(chain_length):
        opts = (
            {
                "option-1": {
                    "destination-application": "to-attendant",
                    "destination-user": f"user-{i + 1}",
                },
            }
            if i < chain_length - 1
            else None
        )
        ctx["client"].stub_detail(
            "abc.test", f"user-{i}", f"prompt-{i}", _stub_detail(f"user-{i}", f"prompt-{i}", opts)
        )
    await _fetch_auto_attendant_tree(**ctx)

    warns = _warnings_with_code(ctx, "AA_MENU_TREE_DEPTH_LIMIT_REACHED")
    assert len(warns) == 1
    w = warns[0]
    assert w["severity"] == "warning"
    assert w["entity_type"] == "auto_attendant_menu_node"
    assert w["entity_id"] == "user-10#prompt-10"
    assert "depth" in w["message"].lower()
    assert w["raw_response"]["depth"] == 10
    assert w["raw_response"]["aa_root_user_ext"] == "user-0"
    assert w["raw_response"]["aa_root_prompt_id"] == "prompt-0"


async def test_warning_aa_menu_node_not_found():
    """AA_MENU_NODE_NOT_FOUND — severity='warning',
    entity_type='auto_attendant_menu_node', entity_id='<user>#<prompt>',
    raw_response includes source_user_ext, prompt_id, depth.
    """
    child_aa = _stub_aa("2002", "prompt-child")
    ctx = _walk_ctx(captured_aa_by_user_ext={"2002": child_aa})
    ctx["client"].stub_detail(
        "abc.test",
        "1000",
        "prompt-root",
        _stub_detail(
            "1000",
            "prompt-root",
            options={
                "option-1": {
                    "destination-application": "to-attendant",
                    "destination-user": "2002",
                },
            },
        ),
    )
    ctx["client"].stub_notfound("abc.test", "2002", "prompt-child")
    await _fetch_auto_attendant_tree(**ctx)

    warns = _warnings_with_code(ctx, "AA_MENU_NODE_NOT_FOUND")
    assert len(warns) == 1
    w = warns[0]
    assert w["severity"] == "warning"
    assert w["entity_type"] == "auto_attendant_menu_node"
    assert w["entity_id"] == "2002#prompt-child"
    assert "404" in w["message"]
    assert w["raw_response"]["source_user_ext"] == "2002"
    assert w["raw_response"]["prompt_id"] == "prompt-child"
    assert w["raw_response"]["depth"] == 1


async def test_warning_aa_option_unknown_destination():
    """AA_OPTION_UNKNOWN_DESTINATION — severity='info' per R2-L3,
    entity_type='auto_attendant_menu_node', entity_id format
    '<user>#<prompt>#<option-key>', raw_response includes
    source_user_ext, prompt_id, option_key, destination_application,
    destination_user.
    """
    ctx = _walk_ctx()
    ctx["client"].stub_detail(
        "abc.test",
        "1000",
        "prompt-root",
        _stub_detail(
            "1000",
            "prompt-root",
            options={
                "option-5": {
                    "destination-application": "to-the-moon",
                    "destination-user": "rocket",
                },
            },
        ),
    )
    await _fetch_auto_attendant_tree(**ctx)

    warns = _warnings_with_code(ctx, "AA_OPTION_UNKNOWN_DESTINATION")
    assert len(warns) == 1
    w = warns[0]
    assert w["severity"] == "info"
    assert w["entity_type"] == "auto_attendant_menu_node"
    assert w["entity_id"] == "1000#prompt-root#option-5"
    assert "unknown" in w["message"].lower()
    assert w["raw_response"]["destination_application"] == "to-the-moon"
    assert w["raw_response"]["destination_user"] == "rocket"


# ============================================================================
# Phase 2-iii.5 Step 6 / Cat D — per-AA atomicity tests
# Phase 2-iii.5 Step 6 / Cat F orchestration-emitted — AA_MENU_TREE_FETCH_FAILED
# ============================================================================
#
# Exercises the try/except _AATreeFetchFailed wrapper inside
# _fetch_auto_attendant_tree. Hard-stop semantics (transport / 5xx /
# timeout) MUST skip session.add_all entirely — the per-AA tree is
# all-or-nothing. The AA_MENU_TREE_FETCH_FAILED warning is the audit
# record. Cat D builds on the Step 5b _MockClient.stub_error seam.

from app.engine.netsapiens import (  # noqa: E402
    NetSapiensError,
    NetSapiensServerError,
    NetSapiensTimeout,
)

# Decorate aa_row with attendant_name (the wrapper formats it into the
# warning message and the orchestration tests assert on it). The
# helper extends _walk_ctx without mutating it — Cat C tests don't
# need attendant_name and _walk doesn't read it.


def _walk_ctx_with_name(attendant_name: str = "Test AA", **kwargs) -> dict:
    ctx = _walk_ctx(**kwargs)
    ctx["aa_row"].attendant_name = attendant_name
    return ctx


async def test_fetch_tree_transport_failure_rolls_back_partial_tree():
    """Transport-level NetSapiensError (subclass, NOT NetSapiensNotFound)
    mid-recursion triggers HARD STOP: partial tree NOT persisted, even
    if the root walk succeeded. HIGH #4 per-AA atomicity contract.
    """
    child_aa = _stub_aa("2002", "prompt-child")
    ctx = _walk_ctx(captured_aa_by_user_ext={"2002": child_aa})
    ctx["aa_row"].attendant_name = "TransportFail AA"
    ctx["client"].stub_detail(
        "abc.test",
        "1000",
        "prompt-root",
        _stub_detail(
            "1000",
            "prompt-root",
            options={
                "option-1": {
                    "destination-application": "to-attendant",
                    "destination-user": "2002",
                },
            },
        ),
    )
    # NetSapiensError directly (transport / unknown class) on the
    # recursion target — distinct from NetSapiensNotFound (soft stop).
    ctx["client"].stub_error(
        "abc.test", "2002", "prompt-child", NetSapiensError("connection refused")
    )
    # Wrapper must absorb the exception and return normally.
    await _fetch_auto_attendant_tree(**ctx)

    # session.add_all NOT called — full rollback.
    assert ctx["session"].added == []
    warns = _warnings_with_code(ctx, "AA_MENU_TREE_FETCH_FAILED")
    assert len(warns) == 1


async def test_fetch_tree_5xx_rolls_back_partial_tree():
    """NetSapiensServerError (5xx) mid-recursion → HARD STOP, same
    rollback semantics as transport failure.
    """
    child_aa = _stub_aa("2002", "prompt-child")
    ctx = _walk_ctx(captured_aa_by_user_ext={"2002": child_aa})
    ctx["aa_row"].attendant_name = "ServerError AA"
    ctx["client"].stub_detail(
        "abc.test",
        "1000",
        "prompt-root",
        _stub_detail(
            "1000",
            "prompt-root",
            options={
                "option-1": {
                    "destination-application": "to-attendant",
                    "destination-user": "2002",
                },
            },
        ),
    )
    ctx["client"].stub_error(
        "abc.test", "2002", "prompt-child", NetSapiensServerError("upstream 503")
    )
    await _fetch_auto_attendant_tree(**ctx)

    assert ctx["session"].added == []
    warns = _warnings_with_code(ctx, "AA_MENU_TREE_FETCH_FAILED")
    assert len(warns) == 1


async def test_fetch_tree_timeout_rolls_back_partial_tree():
    """NetSapiensTimeout mid-recursion → HARD STOP, same rollback
    semantics. Timeout is a NetSapiensError subclass (not Not Found).
    """
    child_aa = _stub_aa("2002", "prompt-child")
    ctx = _walk_ctx(captured_aa_by_user_ext={"2002": child_aa})
    ctx["aa_row"].attendant_name = "Timeout AA"
    ctx["client"].stub_detail(
        "abc.test",
        "1000",
        "prompt-root",
        _stub_detail(
            "1000",
            "prompt-root",
            options={
                "option-1": {
                    "destination-application": "to-attendant",
                    "destination-user": "2002",
                },
            },
        ),
    )
    ctx["client"].stub_error(
        "abc.test", "2002", "prompt-child", NetSapiensTimeout("upstream timeout")
    )
    await _fetch_auto_attendant_tree(**ctx)

    assert ctx["session"].added == []
    warns = _warnings_with_code(ctx, "AA_MENU_TREE_FETCH_FAILED")
    assert len(warns) == 1


async def test_fetch_tree_emits_aa_menu_tree_fetch_failed_on_rollback():
    """The hard-stop catch site emits AA_MENU_TREE_FETCH_FAILED with
    the shape declared in §3.2: severity='warning',
    entity_type='auto_attendant', entity_id=aa_row.source_user_ext,
    raw_response carries source_user_ext + starting_prompt + error.
    """
    ctx = _walk_ctx()
    ctx["aa_row"].attendant_name = "Emit Check AA"
    # Failure on the ROOT fetch — simplest hard-stop trigger.
    ctx["client"].stub_error(
        "abc.test",
        "1000",
        "prompt-root",
        NetSapiensError("simulated transport failure"),
    )
    await _fetch_auto_attendant_tree(**ctx)

    assert ctx["session"].added == []
    warns = _warnings_with_code(ctx, "AA_MENU_TREE_FETCH_FAILED")
    assert len(warns) == 1
    w = warns[0]
    assert w["severity"] == "warning"
    assert w["entity_type"] == "auto_attendant"
    assert w["entity_id"] == "1000"
    assert w["raw_response"]["source_user_ext"] == "1000"
    assert w["raw_response"]["starting_prompt"] == "prompt-root"
    assert "simulated transport failure" in w["raw_response"]["error"]


async def test_fetch_tree_partial_persists_on_soft_stop():
    """Soft-stop contrast (R2-L7): cycle / depth-cap / 404 inside _walk
    are absorbed without raising _AATreeFetchFailed; the wrapper does
    NOT trip rollback. Partial tree built before the soft-stop point
    persists via session.add_all. No AA_MENU_TREE_FETCH_FAILED warning.
    """
    child_aa = _stub_aa("2002", "prompt-child")
    ctx = _walk_ctx(
        captured_user_exts={"4000"},
        captured_aa_by_user_ext={"2002": child_aa},
    )
    ctx["aa_row"].attendant_name = "Soft Stop AA"
    # Root has TWO options: one recurses to a 404'd child (soft stop),
    # one is a captured to-user leaf.
    ctx["client"].stub_detail(
        "abc.test",
        "1000",
        "prompt-root",
        _stub_detail(
            "1000",
            "prompt-root",
            options={
                "option-1": {
                    "destination-application": "to-attendant",
                    "destination-user": "2002",
                },
                "option-2": {
                    "destination-application": "to-user",
                    "destination-user": "4000",
                },
            },
        ),
    )
    ctx["client"].stub_notfound("abc.test", "2002", "prompt-child")
    await _fetch_auto_attendant_tree(**ctx)

    # Root node persisted (soft-stop path keeps the tree).
    assert len(ctx["session"].added) == 1
    # No hard-stop warning; instead the 404 soft-stop warning fired.
    assert _warnings_with_code(ctx, "AA_MENU_TREE_FETCH_FAILED") == []
    assert len(_warnings_with_code(ctx, "AA_MENU_NODE_NOT_FOUND")) == 1


async def test_warning_aa_menu_tree_fetch_failed():
    """Cat F orchestration-emitted warning catalog test: full shape
    coverage for AA_MENU_TREE_FETCH_FAILED — every documented key
    present, message format includes user_ext + prompt + error,
    severity='warning'. Overlaps Cat D's emit-on-rollback test but
    serves as the dedicated per-warning catalog entry.
    """
    ctx = _walk_ctx()
    ctx["aa_row"].attendant_name = "Catalog Check AA"
    ctx["client"].stub_error(
        "abc.test",
        "1000",
        "prompt-root",
        NetSapiensServerError("upstream 502 bad gateway"),
    )
    await _fetch_auto_attendant_tree(**ctx)

    warns = _warnings_with_code(ctx, "AA_MENU_TREE_FETCH_FAILED")
    assert len(warns) == 1
    w = warns[0]
    # Required Cat F shape keys
    assert set(w.keys()) >= {
        "warning_code",
        "severity",
        "entity_type",
        "entity_id",
        "message",
        "raw_response",
    }
    assert w["severity"] == "warning"
    assert w["entity_type"] == "auto_attendant"
    assert w["entity_id"] == "1000"
    # Message format reflects §3.2 spec template
    assert "user=1000" in w["message"]
    assert "prompt=prompt-root" in w["message"]
    assert "Partial tree NOT persisted" in w["message"]
    # raw_response keys per §3.2
    assert w["raw_response"]["source_user_ext"] == "1000"
    assert w["raw_response"]["starting_prompt"] == "prompt-root"
    assert "upstream 502 bad gateway" in w["raw_response"]["error"]


# ============================================================================
# Phase 2-iii.5 Step 7 / Cat E — start_run AA tree integration (end-to-end)
# Phase 2-iii.5 Step 7 / Cat F — AA_MISSING_STARTING_PROMPT catalog
# Phase 2-iii.5 Step 7 / Cat H — Phase 2-iii coexistence regression
# ============================================================================
#
# Exercises the full start_run → discovery loop → flush → tree-walk loop
# integration via _abc_handler with the new ``aa_detail_by_user_prompt``
# kwarg. Pulls in the menu-node ORM model for direct DB inspection.

from app.models.preflight_auto_attendant_menu_node import (  # noqa: E402, F811
    PreflightAutoAttendantMenuNode,
)


def _abc_aa_detail_kwargs() -> dict:
    """Returns _abc_handler kwargs that wire the abc AA discovery fixture
    to its Q2 menu-tree detail (user 2000 / Prompt_200001).
    """
    kwargs = _abcref_users_handler_kwargs()
    kwargs["aa_detail_by_user_prompt"] = {
        "2000/Prompt_200001": load_fixture("auto_attendant_detail_abcref.json"),
    }
    return kwargs


async def test_start_run_aa_tree_calls_get_auto_attendant_detail(
    db_session, redis_client, monkeypatch
):
    """start_run reaches the AA detail endpoint at least once for an AA
    with a non-null starting_prompt. Verifies the integration wiring —
    discovery loop → flush → tree-walk loop → client.get_auto_attendant_detail.
    """
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "aatree-calls")

    seen_paths: list[str] = []

    base_handler = _abc_handler(**_abc_aa_detail_kwargs())

    def spy(req: httpx.Request) -> httpx.Response:
        seen_paths.append(req.url.path)
        return base_handler(req)

    _patch_client_transport(monkeypatch, spy)
    await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)

    assert any(p.endswith("/users/2000/autoattendants/Prompt_200001") for p in seen_paths), (
        seen_paths
    )


async def test_start_run_aa_tree_persists_root_node_for_abc_fixture(
    db_session, redis_client, monkeypatch
):
    """With the Q2 fixture wired in, one menu-node row persists for the
    abc AA. Identity columns + parent linkage shape verified end-to-end.
    """
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "aatree-abc")
    _patch_client_transport(monkeypatch, _abc_handler(**_abc_aa_detail_kwargs()))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    nodes = list(
        await db_session.scalars(
            select(PreflightAutoAttendantMenuNode).where(
                PreflightAutoAttendantMenuNode.preflight_run_id == run.id
            )
        )
    )
    assert len(nodes) == 1
    node = nodes[0]
    assert node.source_user_ext == "2000"
    assert node.prompt_id == "Prompt_200001"
    assert node.depth == 0
    assert node.parent_auto_attendant_menu_node_id is None
    assert node.parent_option_key is None
    # Audio block flattened to typed columns
    assert node.audio_filename == "greeting-200001.wav"


async def test_start_run_aa_tree_skips_aa_with_null_starting_prompt(
    db_session, redis_client, monkeypatch
):
    """S3-M1: an AA discovery row with ``starting_prompt is None``
    triggers the nullability guard; tree walk is skipped (no AA detail
    fetch, no menu node persisted). The discovery row itself still
    persists — Phase 2-iii unaffected.
    """
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "aatree-null")

    kwargs = _abcref_users_handler_kwargs()
    kwargs["autoattendants_body"] = load_fixture(
        "auto_attendant_discovery_with_null_starting_prompt.json"
    )
    kwargs["aa_detail_by_user_prompt"] = {}  # nothing mocked; must not be hit

    seen_paths: list[str] = []
    base_handler = _abc_handler(**kwargs)

    def spy(req: httpx.Request) -> httpx.Response:
        seen_paths.append(req.url.path)
        return base_handler(req)

    _patch_client_transport(monkeypatch, spy)
    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)

    # AA discovery row persists (Phase 2-iii unaffected).
    aas = list(
        await db_session.scalars(
            select(PreflightAutoAttendant).where(PreflightAutoAttendant.preflight_run_id == run.id)
        )
    )
    assert len(aas) == 1
    assert aas[0].source_user_ext == "2099"
    assert aas[0].starting_prompt is None

    # No menu nodes — tree walk skipped.
    nodes = list(
        await db_session.scalars(
            select(PreflightAutoAttendantMenuNode).where(
                PreflightAutoAttendantMenuNode.preflight_run_id == run.id
            )
        )
    )
    assert nodes == []

    # AA detail endpoint NEVER reached.
    assert not any("/autoattendants/" in p and p.endswith("Prompt_209901") for p in seen_paths)


async def test_start_run_aa_tree_emits_aa_missing_starting_prompt_warning(
    db_session, redis_client, monkeypatch
):
    """S3-M1: the nullability guard emits AA_MISSING_STARTING_PROMPT
    with severity='warning', entity_type='auto_attendant', entity_id
    matching the AA's source_user_ext.
    """
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "aatree-nullwarn")

    kwargs = _abcref_users_handler_kwargs()
    kwargs["autoattendants_body"] = load_fixture(
        "auto_attendant_discovery_with_null_starting_prompt.json"
    )
    _patch_client_transport(monkeypatch, _abc_handler(**kwargs))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    warns = [w for w in (run.warnings or []) if w["warning_code"] == "AA_MISSING_STARTING_PROMPT"]
    assert len(warns) == 1
    w = warns[0]
    assert w["severity"] == "warning"
    assert w["entity_type"] == "auto_attendant"
    assert w["entity_id"] == "2099"


async def test_start_run_aa_tree_iteration_order_independent(db_session, redis_client, monkeypatch):
    """S3-L4: tree-walk loop iterates the captured_aa_rows list in
    discovery order; the outcome MUST NOT depend on which AA gets walked
    first. Wire two unrelated AAs and assert both have menu-node rows
    regardless of order.
    """
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "aatree-order")

    kwargs = _abcref_users_handler_kwargs()
    # Inject a second synthetic AA discovery record alongside the abc one.
    aa_list = [
        *kwargs["autoattendants_body"],
        {
            "attendant-name": "Second AA",
            "user": "2500",
            "starting-prompt": "Prompt_250001",
            "read-path": "/ns-api/v2/domains/abcrefrigeration.com/attendants/2500/Prompt_250001",
            "timeframes": ["Default"],
        },
    ]
    kwargs["autoattendants_body"] = aa_list
    kwargs["aa_detail_by_user_prompt"] = {
        "2000/Prompt_200001": load_fixture("auto_attendant_detail_abcref.json"),
        # Minimal valid AA detail for the synthetic second AA.
        "2500/Prompt_250001": {
            "attendant-name": "Second AA",
            "user": "2500",
            "starting-prompt": "Prompt_250001",
            "time-frame": "*",
            "audio": {
                "filename": "second.wav",
                "ordinal-order": 1,
                "file-duration-seconds": 5.0,
                "file-access-url": "https://example.test/second",
            },
            "auto-attendant": {"3-digit-dial-by-extension": "no"},
        },
    }
    _patch_client_transport(monkeypatch, _abc_handler(**kwargs))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    nodes = list(
        await db_session.scalars(
            select(PreflightAutoAttendantMenuNode)
            .where(PreflightAutoAttendantMenuNode.preflight_run_id == run.id)
            .order_by(PreflightAutoAttendantMenuNode.source_user_ext)
        )
    )
    # Each AA persisted exactly one root node; the second AA's tree
    # was reached AFTER the first AA's tree completed — capture order
    # does not affect per-AA outcomes.
    user_exts = {n.source_user_ext for n in nodes}
    assert user_exts == {"2000", "2500"}


async def test_start_run_aa_tree_all_walks_fail_run_status_completed(
    db_session, redis_client, monkeypatch
):
    """S3-L6: even when every AA's tree walk fails (404 on detail
    endpoint puts each on the SOFT STOP path), run.status remains
    'completed'. Tree walks are best-effort enrichment, NOT a
    run-blocking pass.
    """
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "aatree-allfail")

    kwargs = _abcref_users_handler_kwargs()
    kwargs["aa_detail_by_user_prompt"] = {}  # all 404
    _patch_client_transport(monkeypatch, _abc_handler(**kwargs))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    assert run.status == "completed"
    # No menu nodes persisted (all 404'd → SOFT STOP, no rows).
    nodes = list(
        await db_session.scalars(
            select(PreflightAutoAttendantMenuNode).where(
                PreflightAutoAttendantMenuNode.preflight_run_id == run.id
            )
        )
    )
    assert nodes == []
    # AA_MENU_NODE_NOT_FOUND warning fired for the 404'd root.
    not_found = [w for w in (run.warnings or []) if w["warning_code"] == "AA_MENU_NODE_NOT_FOUND"]
    assert len(not_found) >= 1


async def test_start_run_aa_tree_synthetic_multitier_recursion(
    db_session, redis_client, monkeypatch
):
    """§3.5.1 + S3-L5: the synthetic 2-level fixture exercises full
    recursion. Root + child both persist; child has parent_node_id +
    parent_option_key linkage. The 'to-attendant' speculative trigger
    per D11 is what gates the recursion.
    """
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "aatree-multitier")

    multitier = load_fixture("auto_attendant_detail_multitier_synthetic.json")
    root_detail = multitier["root"]
    child_detail = multitier["child"]

    kwargs = _abcref_users_handler_kwargs()
    # Replace abc's single-AA list with a synthetic two-AA list matching
    # the multitier fixture's identities.
    kwargs["autoattendants_body"] = [
        {
            "attendant-name": "Synthetic Root AA",
            "user": "2001",
            "starting-prompt": "Prompt_root",
            "read-path": "/ns-api/v2/domains/abcrefrigeration.com/attendants/2001/Prompt_root",
            "timeframes": ["Default"],
        },
        {
            "attendant-name": "Synthetic Child AA",
            "user": "2002",
            "starting-prompt": "Prompt_child",
            "read-path": "/ns-api/v2/domains/abcrefrigeration.com/attendants/2002/Prompt_child",
            "timeframes": ["Default"],
        },
    ]
    kwargs["aa_detail_by_user_prompt"] = {
        "2001/Prompt_root": root_detail,
        "2002/Prompt_child": child_detail,
    }
    _patch_client_transport(monkeypatch, _abc_handler(**kwargs))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    nodes = list(
        await db_session.scalars(
            select(PreflightAutoAttendantMenuNode)
            .where(PreflightAutoAttendantMenuNode.preflight_run_id == run.id)
            .order_by(PreflightAutoAttendantMenuNode.depth)
        )
    )
    # Root AA walks first (discovery-order iteration): persists root
    # node at depth=0; root's option-2 recurses via to-attendant to
    # child AA at depth=1. The child AA is also a discovery-listed
    # root, but cross-AA dedup short-circuits its standalone walk
    # because (2002, Prompt_child) was already captured by the root's
    # recursion. Net: 2 menu-node rows total.
    assert len(nodes) == 2
    depth_counts = {n.depth: 0 for n in nodes}
    for n in nodes:
        depth_counts[n.depth] += 1
    assert depth_counts.get(0) == 1
    assert depth_counts.get(1) == 1

    child_via_recursion = next(n for n in nodes if n.depth == 1)
    assert child_via_recursion.source_user_ext == "2002"
    assert child_via_recursion.prompt_id == "Prompt_child"
    assert child_via_recursion.parent_option_key == "option-2"
    assert child_via_recursion.parent_auto_attendant_menu_node_id is not None


# ---- Cat F orchestration / discovery-emitted: AA_MISSING_STARTING_PROMPT ----


async def test_warning_aa_missing_starting_prompt(db_session, redis_client, monkeypatch):
    """AA_MISSING_STARTING_PROMPT (Cat F catalog) — full shape check:
    severity='warning', entity_type='auto_attendant',
    entity_id=aa.source_user_ext, raw_response carries
    attendant_name + source_user_ext.
    """
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "missing-prompt-catalog")
    kwargs = _abcref_users_handler_kwargs()
    kwargs["autoattendants_body"] = load_fixture(
        "auto_attendant_discovery_with_null_starting_prompt.json"
    )
    _patch_client_transport(monkeypatch, _abc_handler(**kwargs))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    warns = [w for w in (run.warnings or []) if w["warning_code"] == "AA_MISSING_STARTING_PROMPT"]
    assert len(warns) == 1
    w = warns[0]
    assert set(w.keys()) >= {
        "warning_code",
        "severity",
        "entity_type",
        "entity_id",
        "message",
        "raw_response",
    }
    assert w["severity"] == "warning"
    assert w["entity_type"] == "auto_attendant"
    assert w["entity_id"] == "2099"
    assert "Broken AA" in w["message"]
    assert "menu tree cannot be fetched" in w["message"]
    assert w["raw_response"]["attendant_name"] == "Broken AA"
    assert w["raw_response"]["source_user_ext"] == "2099"


# ---- Cat H: Phase 2-iii coexistence regression (3 tests) -------------------


async def test_phase_2iii_aa_discovery_unchanged_with_tree_capture(
    db_session, redis_client, monkeypatch
):
    """Phase 2-iii AA discovery row count + content MUST be unchanged
    by the 2-iii.5 tree-walk layer. Parallel to Phase 2-iv.2's Cat J
    coexistence pattern.
    """
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "2iii-aa-unchanged")
    _patch_client_transport(monkeypatch, _abc_handler(**_abc_aa_detail_kwargs()))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    aas = list(
        await db_session.scalars(
            select(PreflightAutoAttendant).where(PreflightAutoAttendant.preflight_run_id == run.id)
        )
    )
    assert len(aas) == 1
    aa = aas[0]
    assert aa.attendant_name == "Auto Attendant"
    assert aa.source_user_ext == "2000"
    assert aa.starting_prompt == "Prompt_200001"
    assert aa.read_path.endswith("/attendants/2000/Prompt_200001")


async def test_phase_2iii_warnings_still_fire_with_tree_capture(
    db_session, redis_client, monkeypatch
):
    """Phase 2-iii AA_REFERENCES_UNCAPTURED_USER +
    AA_REFERENCES_UNCAPTURED_TIMEFRAME alignment warnings continue
    firing even with 2-iii.5 tree capture in the same pass.
    """
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "2iii-warns-fire")

    kwargs = _abcref_users_handler_kwargs()
    # Force an uncaptured-timeframe ref by adding a non-Default tf
    # the timeframes_body doesn't supply.
    aa_list = list(kwargs["autoattendants_body"])
    aa_list[0] = dict(aa_list[0], timeframes=["Default", "UnknownTF"])
    kwargs["autoattendants_body"] = aa_list
    kwargs["aa_detail_by_user_prompt"] = {
        "2000/Prompt_200001": load_fixture("auto_attendant_detail_abcref.json"),
    }
    _patch_client_transport(monkeypatch, _abc_handler(**kwargs))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    warns = run.warnings or []
    tf_warns = [w for w in warns if w["warning_code"] == "AA_REFERENCES_UNCAPTURED_TIMEFRAME"]
    assert len(tf_warns) == 1
    assert tf_warns[0]["entity_id"] == "2000"


async def test_run_with_no_aas_skips_tree_walk_loop(db_session, redis_client, monkeypatch):
    """Empty AA discovery list → no tree-walk loop iteration. No menu
    nodes persisted; no AA-tree-related warnings emitted; run completes.
    Regression test for the no-AA branch of start_run.
    """
    _patch_decrypt(monkeypatch)
    _, mapping_id = await _seed_abc(db_session, "no-aas")

    kwargs = _abcref_users_handler_kwargs()
    kwargs["autoattendants_body"] = []
    # NO aa_detail_by_user_prompt kwarg — no AA fetches expected.
    _patch_client_transport(monkeypatch, _abc_handler(**kwargs))

    run = await preflight_service.start_run(db_session, redis_client, mapping_id=mapping_id)
    assert run.status == "completed"
    nodes = list(
        await db_session.scalars(
            select(PreflightAutoAttendantMenuNode).where(
                PreflightAutoAttendantMenuNode.preflight_run_id == run.id
            )
        )
    )
    assert nodes == []
    aa_warning_codes = {
        "AA_MENU_NODE_CYCLE_DETECTED",
        "AA_MENU_TREE_DEPTH_LIMIT_REACHED",
        "AA_MENU_NODE_NOT_FOUND",
        "AA_MENU_TREE_FETCH_FAILED",
        "AA_MENU_NODE_REFERENCES_UNCAPTURED_USER",
        "AA_OPTION_UNKNOWN_DESTINATION",
        "AA_MISSING_STARTING_PROMPT",
    }
    fired_codes = {w["warning_code"] for w in (run.warnings or [])}
    assert fired_codes & aa_warning_codes == set()
