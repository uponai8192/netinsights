"""Route tests for POST /api/preflight-runs."""

from __future__ import annotations

import json
from uuid import uuid4

import fakeredis.aioredis
import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import cache as app_cache
from app.engine.netsapiens import auth as ns_auth
from app.engine.netsapiens import client as ns_client
from tests.helpers import seed_admin_user_with_jwt, seed_tenant_user
from tests.netsapiens_test_helpers import (
    error_response,
    json_response,
    load_fixture,
)

_VALID_SECRET_PAYLOAD = json.dumps(
    {"client_id": "cid", "client_secret": "csec", "username": "u", "password": "p"}
).encode("utf-8")


@pytest.fixture
async def fake_redis(monkeypatch):
    """Patch app.cache.get_redis to return a fakeredis client for this test."""
    r = fakeredis.aioredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr(app_cache, "get_redis", lambda: r)
    try:
        yield r
    finally:
        await r.aclose()


@pytest.fixture(autouse=True)
async def task_session_patch(db_conn, fake_redis, monkeypatch):
    """Phase 2-v: share the test connection with the Celery task's session factory.

    When ``start_preflight_task.delay(...)`` runs in eager mode, the task calls
    ``async_session_factory()`` to open its own session.  Without this patch,
    that session uses a *separate* DB connection and cannot see the
    savepoint-committed data written by the route handler's ``db_session``.

    This fixture rebinds the task's factory to the same connection as
    ``db_conn`` (which ``db_session`` also uses), so savepoint-released writes
    from the route are visible to the task, and vice-versa.

    Also patches ``app.tasks.preflight.get_redis`` to the same FakeRedis
    instance as ``fake_redis`` so the task never touches the real Redis.
    """
    import nest_asyncio

    # Allow asyncio.run() to be called from within the already-running pytest-asyncio
    # event loop (Celery's eager-mode task body calls asyncio.run() internally).
    nest_asyncio.apply()

    factory = async_sessionmaker(
        bind=db_conn,
        expire_on_commit=False,
        class_=AsyncSession,
        join_transaction_mode="create_savepoint",
    )
    monkeypatch.setattr("app.tasks.preflight.async_session_factory", factory)
    monkeypatch.setattr("app.tasks.preflight.get_redis", lambda: fake_redis)


def _patch_netsapiens_transport(monkeypatch, handler) -> None:
    """Shared MockTransport injection for the route-level NetSapiens client.

    The client + auth modules accept a transport kwarg but route code calls
    them without one. Patch both layers to substitute our captured
    MockTransport regardless of what the caller passes.
    """
    monkeypatch.setattr(ns_auth, "decrypt_credential", lambda _enc: _VALID_SECRET_PAYLOAD)
    transport_obj = httpx.MockTransport(handler)
    original_make = ns_client._make_client

    def patched_make(timeout, _transport=None):
        return original_make(timeout, transport_obj)

    monkeypatch.setattr(ns_client, "_make_client", patched_make)

    original_exchange = ns_auth._exchange_password_grant

    async def shimmed_exchange(*, base_url, payload, transport=None, timeout=None):
        # Force our MockTransport in; ignore whatever the caller passed.
        return await original_exchange(
            base_url=base_url, payload=payload, transport=transport_obj, timeout=timeout
        )

    monkeypatch.setattr(ns_auth, "_exchange_password_grant", shimmed_exchange)


async def _seed_mapping_with_credential(
    db_session, tenant_id, user_id, source_domain: str = "claude.com.mv"
) -> tuple:
    """Insert a credential + mapping and commit (route tests need committed seed)."""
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
    await db_session.commit()
    return cred_id, mapping_id


# ----- happy path -------------------------------------------------------------


async def test_post_preflight_201_with_full_capture(
    client, db_session, make_jwt, fake_redis, monkeypatch
):
    tid, uid, token = await seed_tenant_user(db_session, make_jwt)
    _, mapping_id = await _seed_mapping_with_credential(db_session, tid, uid)

    domain_body = load_fixture("domain_claude_com_mv.json")
    addresses_body = load_fixture("addresses_claude_com_mv.json")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == "/ns-api/v2/domains/claude.com.mv":
            return json_response(domain_body)
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/addresses":
            # Mock honors the spec contract — see
            # test_netsapiens_client.py::test_list_addresses_query_string_matches_spec
            # for the standalone URL-contract test. show_all_personal is
            # intentionally absent in 2-i (gotcha #9 — mixed entity types).
            if req.url.params.get("start") != "0":
                return json_response([])
            return json_response(addresses_body)
        # Phase 2-ii + 2-iii endpoints stubbed empty — this happy-path
        # test asserts the 2-i shape still works after later phases landed.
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

    _patch_netsapiens_transport(monkeypatch, handler)

    resp = await client.post(
        "/api/preflight-runs",
        json={"mapping_id": str(mapping_id)},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert resp.status_code == 202, resp.text
    assert resp.json()["status"] == "pending"
    run_id = resp.json()["run_id"]

    get_resp = await client.get(
        f"/api/preflight-runs/{run_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert get_resp.status_code == 200
    body = get_resp.json()
    assert body["status"] == "completed"
    assert body["error_message"] is None
    assert body["warnings"] == []
    assert body["domain"]["source_domain"] == "claude.com.mv"
    assert body["domain"]["area_code"] == 412
    assert body["domain"]["source_emergency_address_id"] == "a-6a065b9f6ff0d"
    assert len(body["addresses"]) == 1
    addr = body["addresses"][0]
    assert addr["scope"] is None  # Phase 2-iv.2 D2: scope demoted to NULL on new captures
    assert addr["is_domain_default"] is True
    assert addr["address_line_1"] == "280 Woodcreek Ln"
    # 2-ii collections present (empty in this scenario)
    assert body["time_frames"] == []
    assert body["phone_numbers"] == []
    assert body["dial_rules"] == []
    # 2-iii collections present (empty in this scenario)
    assert body["users"] == []
    assert body["answer_rules"] == []
    assert body["auto_attendants"] == []
    assert body["call_queues"] == []
    assert body["call_queue_agents"] == []


async def test_get_preflight_returns_run_after_creation(
    client, db_session, make_jwt, fake_redis, monkeypatch
):
    tid, uid, token = await seed_tenant_user(db_session, make_jwt)
    _, mapping_id = await _seed_mapping_with_credential(db_session, tid, uid)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if req.url.path == "/ns-api/v2/domains/claude.com.mv":
            return json_response(load_fixture("domain_claude_com_mv.json"))
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/addresses":
            return json_response([])
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/timeframes":
            return json_response([])
        if req.url.path == "/ns-api/v2/domains/claude.com.mv/phonenumbers":
            return json_response([])
        if req.url.path == ("/ns-api/v2/domains/claude.com.mv/dialplans/claude.com.mv/dialrules"):
            return json_response([])
        # 2-iii endpoints — stubbed empty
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

    _patch_netsapiens_transport(monkeypatch, handler)

    resp = await client.post(
        "/api/preflight-runs",
        json={"mapping_id": str(mapping_id)},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 202
    run_id = resp.json()["run_id"]

    get_resp = await client.get(
        f"/api/preflight-runs/{run_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert get_resp.status_code == 200
    body = get_resp.json()
    assert body["status"] == "completed"
    # Round-trip the 2-ii + 2-iii fields too — GET handles the new schema
    assert body["warnings"] == []
    assert body["time_frames"] == []
    assert body["phone_numbers"] == []
    assert body["dial_rules"] == []
    assert body["users"] == []
    assert body["answer_rules"] == []
    assert body["auto_attendants"] == []
    assert body["call_queues"] == []
    assert body["call_queue_agents"] == []


# ----- auth + rbac ------------------------------------------------------------


async def test_post_preflight_401_without_jwt(client):
    resp = await client.post("/api/preflight-runs", json={"mapping_id": str(uuid4())})
    assert resp.status_code == 401


async def test_post_preflight_403_for_admin_user(client, db_session, make_jwt, fake_redis):
    _, token = await seed_admin_user_with_jwt(db_session, make_jwt)
    resp = await client.post(
        "/api/preflight-runs",
        json={"mapping_id": str(uuid4())},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 403


# ----- mapping-state errors ---------------------------------------------------


async def test_post_preflight_404_when_mapping_missing(client, db_session, make_jwt, fake_redis):
    _, _uid, token = await seed_tenant_user(db_session, make_jwt)
    resp = await client.post(
        "/api/preflight-runs",
        json={"mapping_id": str(uuid4())},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 404


async def test_post_preflight_400_when_mapping_has_no_credential(
    client, db_session, make_jwt, fake_redis
):
    tid, uid, token = await seed_tenant_user(db_session, make_jwt)
    mapping_id = uuid4()
    await db_session.execute(
        text(
            """
            INSERT INTO domain_mappings
              (id, tenant_id, source_domain, destination_domain,
               same_domain_name, postscript_strategy, created_by_user_id)
            VALUES (:id, :tid, 'x.example.com', 'x.example.com', true,
                    'keep', :uid)
            """
        ),
        {"id": mapping_id, "tid": tid, "uid": uid},
    )
    await db_session.commit()

    resp = await client.post(
        "/api/preflight-runs",
        json={"mapping_id": str(mapping_id)},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 400
    assert "source credential" in resp.json()["detail"].lower()


# ----- upstream error mapping -------------------------------------------------


async def test_post_preflight_502_when_credential_rejected(
    client, db_session, make_jwt, fake_redis, monkeypatch
):
    tid, uid, token = await seed_tenant_user(db_session, make_jwt)
    _, mapping_id = await _seed_mapping_with_credential(db_session, tid, uid)

    _patch_netsapiens_transport(
        monkeypatch, lambda req: error_response(401, code=401, message="invalid creds")
    )

    resp = await client.post(
        "/api/preflight-runs",
        json={"mapping_id": str(mapping_id)},
        headers={"Authorization": f"Bearer {token}"},
    )
    # Phase 2-v: POST always returns 202 — NS credential errors are captured
    # as run.status="failed" by the Celery task, not surfaced as HTTP errors.
    assert resp.status_code == 202


async def test_post_preflight_504_on_timeout(client, db_session, make_jwt, fake_redis, monkeypatch):
    tid, uid, token = await seed_tenant_user(db_session, make_jwt)
    _, mapping_id = await _seed_mapping_with_credential(db_session, tid, uid)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        raise httpx.ReadTimeout("simulated timeout", request=req)

    _patch_netsapiens_transport(monkeypatch, handler)

    resp = await client.post(
        "/api/preflight-runs",
        json={"mapping_id": str(mapping_id)},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 202


async def test_post_preflight_404_when_source_domain_missing(
    client, db_session, make_jwt, fake_redis, monkeypatch
):
    tid, uid, token = await seed_tenant_user(db_session, make_jwt)
    _, mapping_id = await _seed_mapping_with_credential(db_session, tid, uid)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        return error_response(404, code=404, message="No Route Found")

    _patch_netsapiens_transport(monkeypatch, handler)

    resp = await client.post(
        "/api/preflight-runs",
        json={"mapping_id": str(mapping_id)},
        headers={"Authorization": f"Bearer {token}"},
    )
    # Phase 2-v: POST always returns 202 — NS domain-not-found errors are
    # captured as run.status="failed" by the Celery task, not HTTP 404.
    assert resp.status_code == 202


# ----- Phase 2-ii full capture chain -----------------------------------------


async def test_post_preflight_2ii_full_capture_returns_routing_entities(
    client, db_session, make_jwt, fake_redis, monkeypatch
):
    """Full 2-ii capture: mixed time-frame shapes (real probe data),
    phone numbers, dial rules. Alignment warning fires for the dial
    rule that references an uncaptured DID.

    Phase 2-ii.5 update: time-frame list returns the discriminated-union
    shape directly; no N+1 detail-fetch mocking needed.
    """
    tid, uid, token = await seed_tenant_user(db_session, make_jwt)
    _, mapping_id = await _seed_mapping_with_credential(db_session, tid, uid)

    domain_body = load_fixture("domain_claude_com_mv.json")
    addresses_body = load_fixture("addresses_claude_com_mv.json")
    timeframes_body = load_fixture("timeframes_claude_com_mv.json")
    # Only capture 1 of the 2 documented DIDs so the warning case fires.
    phonenumbers_body = [
        p
        for p in load_fixture("phonenumbers_claude_com_mv.json")
        if p["phonenumber"] == "14125551212"
    ]
    dialrules_body = load_fixture("dialrules_claude_com_mv.json")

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
        # 2-iii endpoints stubbed empty for this 2-ii-focused test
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

    _patch_netsapiens_transport(monkeypatch, handler)

    resp = await client.post(
        "/api/preflight-runs",
        json={"mapping_id": str(mapping_id)},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 202, resp.text
    run_id = resp.json()["run_id"]
    get_resp = await client.get(
        f"/api/preflight-runs/{run_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert get_resp.status_code == 200
    body = get_resp.json()
    assert body["status"] == "completed"

    # 3 time-frames (2 always + 1 days-of-week)
    assert len(body["time_frames"]) == 3
    types = sorted(f["timeframe_type"] for f in body["time_frames"])
    assert types == ["always", "always", "days-of-week"]
    business = next(f for f in body["time_frames"] if f["timeframe_name"] == "Business Hours")
    assert business["timeframe_type"] == "days-of-week"
    assert len(business["days_of_week_entries"]) == 1
    # always-type rows have no nested entries
    holiday = next(f for f in body["time_frames"] if f["timeframe_name"] == "Holiday")
    assert holiday["days_of_week_entries"] == []

    assert len(body["phone_numbers"]) == 1
    assert body["phone_numbers"][0]["phonenumber"] == "14125551212"

    assert len(body["dial_rules"]) == 5

    # The alignment-warning case fires for the 14125551213 dial rule.
    # Phase 2-iii rotated the warning shape — assert on warning_code +
    # locked fields (severity/entity_type/entity_id/message/raw_response).
    warnings = body["warnings"]
    relevant = [
        w
        for w in warnings
        if w.get("warning_code") == "DIAL_RULE_REFERENCES_UNCAPTURED_PHONENUMBER"
    ]
    assert len(relevant) == 1
    w = relevant[0]
    assert w["severity"] == "warning"
    assert w["entity_type"] == "dial_rule"
    assert w["raw_response"]["extracted_did"] == "14125551213"

    # Phase 2-iii: the route response carries 5 new top-level collections.
    # This test stubs them empty (the dedicated 2-iii route test below
    # exercises the populated case).
    assert body["users"] == []
    assert body["answer_rules"] == []
    assert body["auto_attendants"] == []
    assert body["call_queues"] == []
    assert body["call_queue_agents"] == []


# ----- Phase 2-iii full capture chain ----------------------------------------


async def test_post_preflight_2iii_full_capture_returns_user_entities(
    client, db_session, make_jwt, fake_redis, monkeypatch
):
    """Full 2-iii capture against the abcrefrigeration.com probe shape:
    10 users (5 standard + 1 AA + 1 queue + 3 parks), 1 answer rule
    (Shawna's), 1 AA discovery, 4 callqueues, 6 agents.
    """
    tid, uid, token = await seed_tenant_user(db_session, make_jwt)
    cred_id = uuid4()
    mapping_id = uuid4()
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
            "tid": tid,
            "blob": b"x" * 16,
            "iv": b"x" * 12,
            "tag": b"x" * 16,
            "uid": uid,
        },
    )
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
            "tid": tid,
            "sd": "abcrefrigeration.com",
            "cred": cred_id,
            "uid": uid,
        },
    )
    await db_session.commit()

    domain_body = {
        **load_fixture("domain_claude_com_mv.json"),
        "domain": "abcrefrigeration.com",
    }
    users_list = load_fixture("users_abcrefrigeration_com.json")
    user_detail_map = {u["user"]: dict(u, **{"recording-configuration": "no"}) for u in users_list}
    user_detail_map["221"] = load_fixture("user_detail_shawna.json")
    user_detail_map["2000"] = load_fixture("user_detail_aa_abcref.json")
    user_detail_map["701"] = load_fixture("user_detail_park_abcref.json")
    answer_rules_by_ext = {"221": load_fixture("user_answer_rules_shawna.json")}
    aas_body = load_fixture("autoattendants_abcrefrigeration_com.json")
    callqueues_body = load_fixture("callqueues_abcrefrigeration_com.json")
    cq_detail_map = {
        "2001": load_fixture("callqueue_detail_2001.json"),
        "701": load_fixture("callqueue_detail_701.json"),
        "702": load_fixture("callqueue_detail_701.json"),
        "703": load_fixture("callqueue_detail_701.json"),
    }
    agents_body = load_fixture("agents_bulk_abcrefrigeration_com.json")

    user_detail_prefix = "/ns-api/v2/domains/abcrefrigeration.com/users/"
    cq_detail_prefix = "/ns-api/v2/domains/abcrefrigeration.com/callqueues/"

    def handler(req: httpx.Request) -> httpx.Response:
        p = req.url.path
        if p == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if p == "/ns-api/v2/domains/abcrefrigeration.com":
            return json_response(domain_body)
        if p == "/ns-api/v2/domains/abcrefrigeration.com/addresses":
            return json_response([])
        if p == "/ns-api/v2/domains/abcrefrigeration.com/timeframes":
            return json_response([])
        if p == "/ns-api/v2/domains/abcrefrigeration.com/phonenumbers":
            return json_response([])
        if p == (
            "/ns-api/v2/domains/abcrefrigeration.com/dialplans/abcrefrigeration.com/dialrules"
        ):
            return json_response([])
        if p == "/ns-api/v2/domains/abcrefrigeration.com/users":
            return json_response(users_list)
        if p == "/ns-api/v2/domains/abcrefrigeration.com/autoattendants":
            return json_response(aas_body)
        if p == "/ns-api/v2/domains/abcrefrigeration.com/callqueues":
            return json_response(callqueues_body)
        if p == "/ns-api/v2/domains/abcrefrigeration.com/agents":
            return json_response(agents_body)
        # 2-iv endpoints: stub empty so capture chain completes.
        if p == "/ns-api/v2/domains/abcrefrigeration.com/phones":
            return json_response([])
        if p.startswith(user_detail_prefix):
            tail = p[len(user_detail_prefix) :]
            if tail.endswith("/answerrules"):
                ext = tail[: -len("/answerrules")]
                return json_response(answer_rules_by_ext.get(ext, []))
            if tail.endswith("/devices"):
                return json_response([])
            if "/autoattendants/" in tail:
                # Phase 2-iii.5: AA menu-tree fetch. No fixture data
                # for menu trees in this test — 404 puts _walk on the
                # SOFT STOP path (AA_MENU_NODE_NOT_FOUND warning, no
                # menu node persistence, run completes per S3-L6).
                return error_response(404)
            return json_response(user_detail_map.get(tail, {}))
        if p.startswith(cq_detail_prefix):
            ext = p[len(cq_detail_prefix) :]
            return json_response(cq_detail_map.get(ext, {}))
        return error_response(500)

    _patch_netsapiens_transport(monkeypatch, handler)

    resp = await client.post(
        "/api/preflight-runs",
        json={"mapping_id": str(mapping_id)},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 202, resp.text
    run_id = resp.json()["run_id"]
    get_resp = await client.get(
        f"/api/preflight-runs/{run_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert get_resp.status_code == 200
    body = get_resp.json()
    assert body["status"] == "completed"

    # Users: 10 across 3 variants
    assert len(body["users"]) == 10
    variants = sorted(u["classify_variant"] for u in body["users"])
    assert variants.count("standard") == 5
    assert variants.count("auto_attendant") == 1
    assert variants.count("queue_or_park") == 4

    # is_destination_writable per §3.3 (queue_or_park flipped to False
    # 2026-06-22 — backing users are owned by write_call_queue's
    # auto-generation; writing them as standalone users collides).
    for u in body["users"]:
        if u["classify_variant"] in ("auto_attendant", "queue_or_park"):
            assert u["is_destination_writable"] is False
        elif u["classify_variant"] == "standard":
            assert u["is_destination_writable"] is True

    # Answer rules: flat top-level (Section 6.1.3); 1 rule for Shawna
    assert len(body["answer_rules"]) == 1
    assert body["answer_rules"][0]["source_user_ext"] == "221"
    assert body["answer_rules"][0]["source_time_frame_name"] == "*"

    # AAs: 1
    assert len(body["auto_attendants"]) == 1
    assert body["auto_attendants"][0]["source_user_ext"] == "2000"

    # Call queues: 4 (1 Ring All + 3 parks)
    assert len(body["call_queues"]) == 4
    types = sorted(q["callqueue_dispatch_type"] for q in body["call_queues"])
    assert types == ["-", "-", "-", "Ring All"]

    # Agents: 6, all on queue 2001
    assert len(body["call_queue_agents"]) == 6
    assert {a["source_callqueue_ext"] for a in body["call_queue_agents"]} == {"2001"}


# ============================================================================
# Phase 2-iv: route-level tests for phones + user_devices (5 tests)
# ============================================================================


async def _seed_abc_mapping_route(db_session, make_jwt) -> tuple[str, str]:
    """Seed tenant + admin user + abc credential + abc mapping for route tests.

    Mirrors the inline pattern from test_post_preflight_2iii_full_capture
    but factored out for the 5 Phase 2-iv tests below.

    Returns (token, mapping_id_str).
    """
    tid, uid, token = await seed_tenant_user(db_session, make_jwt)
    cred_id = uuid4()
    mapping_id = uuid4()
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
            "tid": tid,
            "blob": b"x" * 16,
            "iv": b"x" * 12,
            "tag": b"x" * 16,
            "uid": uid,
        },
    )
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
            "tid": tid,
            "sd": "abcrefrigeration.com",
            "cred": cred_id,
            "uid": uid,
        },
    )
    await db_session.commit()
    return token, str(mapping_id)


def _shawna_only_route_handler(phones_body=None, user_devices_by_ext=None):
    """Build a minimal route handler: 1 standard user (Shawna ext 221)
    + caller-supplied phones + user_devices. All 2-iii bodies empty so
    capture chain completes without extra noise."""
    domain_body = {
        **load_fixture("domain_claude_com_mv.json"),
        "domain": "abcrefrigeration.com",
    }
    users_list = [
        {
            "user": "221",
            "domain": "abcrefrigeration.com",
            "login-username": "221@abcrefrigeration.com",
            "service-code": "",
        }
    ]
    shawna_detail = load_fixture("user_detail_shawna.json")
    user_detail_map = {"221": shawna_detail}
    user_detail_prefix = "/ns-api/v2/domains/abcrefrigeration.com/users/"
    phones_body = phones_body if phones_body is not None else []
    user_devices_by_ext = user_devices_by_ext or {}

    def handler(req: httpx.Request) -> httpx.Response:
        p = req.url.path
        if p == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if p == "/ns-api/v2/domains/abcrefrigeration.com":
            return json_response(domain_body)
        if p == "/ns-api/v2/domains/abcrefrigeration.com/addresses":
            return json_response([])
        if p == "/ns-api/v2/domains/abcrefrigeration.com/timeframes":
            return json_response([])
        if p == "/ns-api/v2/domains/abcrefrigeration.com/phonenumbers":
            return json_response([])
        if p == (
            "/ns-api/v2/domains/abcrefrigeration.com/dialplans/abcrefrigeration.com/dialrules"
        ):
            return json_response([])
        if p == "/ns-api/v2/domains/abcrefrigeration.com/users":
            return json_response(users_list)
        if p == "/ns-api/v2/domains/abcrefrigeration.com/autoattendants":
            return json_response([])
        if p == "/ns-api/v2/domains/abcrefrigeration.com/callqueues":
            return json_response([])
        if p == "/ns-api/v2/domains/abcrefrigeration.com/agents":
            return json_response([])
        if p == "/ns-api/v2/domains/abcrefrigeration.com/phones":
            return json_response(phones_body)
        if p.startswith(user_detail_prefix):
            tail = p[len(user_detail_prefix) :]
            if tail.endswith("/answerrules"):
                return json_response([])
            if tail.endswith("/devices"):
                ext = tail[: -len("/devices")]
                return json_response(user_devices_by_ext.get(ext, []))
            if "/autoattendants/" in tail:
                # Phase 2-iii.5: AA menu-tree fetch — defensive 404.
                # aas_body is empty in this handler so no AA detail
                # fetches actually fire, but the branch keeps the
                # handler robust against future AA list additions.
                return error_response(404)
            return json_response(user_detail_map.get(tail, {}))
        return error_response(500)

    return handler


async def test_post_preflight_2iv_response_includes_phones_collection(
    client, db_session, make_jwt, fake_redis, monkeypatch
):
    token, mapping_id = await _seed_abc_mapping_route(db_session, make_jwt)
    handler = _shawna_only_route_handler(
        phones_body=load_fixture("phones_abcrefrigeration_com.json")
    )
    _patch_netsapiens_transport(monkeypatch, handler)

    resp = await client.post(
        "/api/preflight-runs",
        json={"mapping_id": mapping_id},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 202, resp.text
    run_id = resp.json()["run_id"]
    get_resp = await client.get(
        f"/api/preflight-runs/{run_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert get_resp.status_code == 200
    body = get_resp.json()
    assert "phones" in body
    assert len(body["phones"]) == 3
    macs = sorted(p["device_provisioning_mac_address"] for p in body["phones"])
    assert macs == ["249ad880eb05", "249ad880eb87", "249ad880ebcb"]


async def test_post_preflight_2iv_response_includes_user_devices_collection_with_classify_endpoint_type(
    client, db_session, make_jwt, fake_redis, monkeypatch
):
    token, mapping_id = await _seed_abc_mapping_route(db_session, make_jwt)
    handler = _shawna_only_route_handler(
        user_devices_by_ext={"221": load_fixture("user_devices_shawna_abcref.json")}
    )
    _patch_netsapiens_transport(monkeypatch, handler)

    resp = await client.post(
        "/api/preflight-runs",
        json={"mapping_id": mapping_id},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 202, resp.text
    run_id = resp.json()["run_id"]
    get_resp = await client.get(
        f"/api/preflight-runs/{run_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert get_resp.status_code == 200
    body = get_resp.json()
    assert "user_devices" in body
    assert len(body["user_devices"]) == 4
    by_device = {d["device"]: d["classify_endpoint_type"] for d in body["user_devices"]}
    assert by_device["221c"] == "physical_phone_active"
    assert by_device["221a"] == "acrobits_softphone"
    assert by_device["221i"] == "netsapiens_mobile_ios"
    assert by_device["221"] == "physical_phone_ghost"


async def test_post_preflight_phone_schema_field_completeness(
    client, db_session, make_jwt, fake_redis, monkeypatch
):
    """Verify all 24 SIP URI keys + load-bearing identity/audit keys
    appear in each phone response object."""
    token, mapping_id = await _seed_abc_mapping_route(db_session, make_jwt)
    handler = _shawna_only_route_handler(
        phones_body=load_fixture("phones_abcrefrigeration_com.json")
    )
    _patch_netsapiens_transport(monkeypatch, handler)

    resp = await client.post(
        "/api/preflight-runs",
        json={"mapping_id": mapping_id},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 202, resp.text
    run_id = resp.json()["run_id"]
    get_resp = await client.get(
        f"/api/preflight-runs/{run_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert get_resp.status_code == 200
    body = get_resp.json()
    phone = body["phones"][0]
    for i in range(1, 25):
        assert f"device_provisioning_sip_uri_{i}" in phone, f"missing SIP URI slot {i}"
    for key in (
        "id",
        "source_domain",
        "device_provisioning_mac_address",
        "device_models_brand_and_model",
        "reseller",
        "device_provisioning_password_present",
        "captured_at",
    ):
        assert key in phone, f"missing key {key}"


async def test_post_preflight_user_device_schema_field_completeness(
    client, db_session, make_jwt, fake_redis, monkeypatch
):
    """Verify classify_endpoint_type, is_destination_writable, all
    required identity + classification keys present."""
    token, mapping_id = await _seed_abc_mapping_route(db_session, make_jwt)
    handler = _shawna_only_route_handler(
        user_devices_by_ext={"221": load_fixture("user_devices_shawna_abcref.json")}
    )
    _patch_netsapiens_transport(monkeypatch, handler)

    resp = await client.post(
        "/api/preflight-runs",
        json={"mapping_id": mapping_id},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 202, resp.text
    run_id = resp.json()["run_id"]
    get_resp = await client.get(
        f"/api/preflight-runs/{run_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert get_resp.status_code == 200
    body = get_resp.json()
    d = body["user_devices"][0]
    for key in (
        "id",
        "source_domain",
        "source_user_ext",
        "device",
        "classify_endpoint_type",
        "is_destination_writable",
        "device_provisioning_password_present",
        "device_sip_registration_password_present",
        "captured_at",
    ):
        assert key in d, f"missing key {key}"


async def test_post_preflight_passwords_not_exposed_in_response(
    client, db_session, make_jwt, fake_redis, monkeypatch
):
    """CRITICAL security boundary: no _encrypted, _iv, _auth_tag, or
    encrypted_dek keys in response JSON. Only _present booleans."""
    token, mapping_id = await _seed_abc_mapping_route(db_session, make_jwt)
    handler = _shawna_only_route_handler(
        phones_body=load_fixture("phones_abcrefrigeration_com.json"),
        user_devices_by_ext={"221": load_fixture("user_devices_shawna_abcref.json")},
    )
    _patch_netsapiens_transport(monkeypatch, handler)

    resp = await client.post(
        "/api/preflight-runs",
        json={"mapping_id": mapping_id},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 202, resp.text
    run_id = resp.json()["run_id"]
    get_resp = await client.get(
        f"/api/preflight-runs/{run_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert get_resp.status_code == 200
    body = get_resp.json()
    forbidden = ("_encrypted", "_iv", "_auth_tag", "encrypted_dek")
    for collection_name in ("phones", "user_devices"):
        for item in body[collection_name]:
            for key in item:
                assert not any(f in key for f in forbidden), (
                    f"SECURITY LEAK: {collection_name}[*].{key} exposes ciphertext"
                )


# ============================================================================
# Phase 2-iv.2 Step 8 / Category G — router schema tests for
# PreflightAddressReferenceSchema + address_references collection.
# ============================================================================


def _route_handler_with_addresses(
    addresses_body=None,
    user_emergency_address_id=None,
    user_devices_by_ext=None,
):
    """Route-test handler variant exposing /addresses + per-user E911
    override + /devices, for 2-iv.2 Cat G tests that need address
    reference rows in the response. Mirrors _shawna_only_route_handler
    shape for endpoints that don't matter to the test (all empty).
    """
    domain_body = {
        **load_fixture("domain_claude_com_mv.json"),
        "domain": "abcrefrigeration.com",
    }
    addresses_body = addresses_body if addresses_body is not None else []
    user_devices_by_ext = user_devices_by_ext or {}
    users_list = [
        {
            "user": "221",
            "domain": "abcrefrigeration.com",
            "login-username": "221@abcrefrigeration.com",
            "service-code": "",
        }
    ]
    shawna_detail = dict(load_fixture("user_detail_shawna.json"))
    if user_emergency_address_id is not None:
        shawna_detail["emergency-address-id"] = user_emergency_address_id
    user_detail_map = {"221": shawna_detail}
    user_detail_prefix = "/ns-api/v2/domains/abcrefrigeration.com/users/"

    def handler(req: httpx.Request) -> httpx.Response:
        p = req.url.path
        if p == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if p == "/ns-api/v2/domains/abcrefrigeration.com":
            return json_response(domain_body)
        if p == "/ns-api/v2/domains/abcrefrigeration.com/addresses":
            return json_response(addresses_body)
        if p == "/ns-api/v2/domains/abcrefrigeration.com/timeframes":
            return json_response([])
        if p == "/ns-api/v2/domains/abcrefrigeration.com/phonenumbers":
            return json_response([])
        if p == (
            "/ns-api/v2/domains/abcrefrigeration.com/dialplans/abcrefrigeration.com/dialrules"
        ):
            return json_response([])
        if p == "/ns-api/v2/domains/abcrefrigeration.com/users":
            return json_response(users_list)
        if p == "/ns-api/v2/domains/abcrefrigeration.com/autoattendants":
            return json_response([])
        if p == "/ns-api/v2/domains/abcrefrigeration.com/callqueues":
            return json_response([])
        if p == "/ns-api/v2/domains/abcrefrigeration.com/agents":
            return json_response([])
        if p == "/ns-api/v2/domains/abcrefrigeration.com/phones":
            return json_response([])
        if p.startswith(user_detail_prefix):
            tail = p[len(user_detail_prefix) :]
            if tail.endswith("/answerrules"):
                return json_response([])
            if tail.endswith("/devices"):
                ext = tail[: -len("/devices")]
                return json_response(user_devices_by_ext.get(ext, []))
            if "/autoattendants/" in tail:
                # Phase 2-iii.5: AA menu-tree fetch — defensive 404.
                # aas_body is empty in this handler so no AA detail
                # fetches actually fire, but the branch keeps the
                # handler robust against future AA list additions.
                return error_response(404)
            return json_response(user_detail_map.get(tail, {}))
        return error_response(500)

    return handler


# Minimal address record helpers — only the fields the NetSapiens Address
# Pydantic model + downstream derivation read. Keeps inline test data
# compact and reviewable.
def _addr_record(source_id: str, user: str = "*", domain_default: bool = False) -> dict:
    return {
        "emergency-address-id": source_id,
        "domain": "abcrefrigeration.com",
        "user": user,
        "domain_default": domain_default,
    }


def _device_record(device: str, mac: str, emergency_address_id: str = "") -> dict:
    return {
        "device": device,
        "domain": "abcrefrigeration.com",
        "user": "221",
        "device-provisioning-mac-address": mac,
        "emergency-address-id": emergency_address_id,
    }


# Locked 9-field set per §4.1 — duplicated here so a drift between
# schema and test surfaces as a set-diff at assertion time.
_LOCKED_ADDRESS_REFERENCE_FIELDS = {
    "id",
    "preflight_address_id",
    "source_emergency_address_id",
    "reference_scope",
    "referencing_entity_type",
    "source_user_ext",
    "source_device_id",
    "created_at",
    "updated_at",
}


async def test_get_run_response_includes_address_references_key(
    client, db_session, make_jwt, fake_redis, monkeypatch
):
    """Phase 2-iv.2 §4.2: PreflightRunDetail gains an
    ``address_references`` top-level field. The key must be present
    on every run response, even when the underlying collection is
    empty (Field(default_factory=list) per §4.2).
    """
    token, mapping_id = await _seed_abc_mapping_route(db_session, make_jwt)
    handler = _route_handler_with_addresses()
    _patch_netsapiens_transport(monkeypatch, handler)

    resp = await client.post(
        "/api/preflight-runs",
        json={"mapping_id": mapping_id},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 202, resp.text
    run_id = resp.json()["run_id"]
    get_resp = await client.get(
        f"/api/preflight-runs/{run_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert get_resp.status_code == 200
    body = get_resp.json()
    assert "address_references" in body


async def test_address_references_schema_field_exposure_audit(
    client, db_session, make_jwt, fake_redis, monkeypatch
):
    """Per §4.1 + §5.1 Round 3 lock: PreflightAddressReferenceSchema
    exposes EXACTLY 9 fields and OMITS the 3 denormalized FKs
    (tenant_id, preflight_run_id, preflight_domain_id) per the
    Phase 2-iv PreflightPhoneSchema precedent.

    Dual-concern coverage:
      - AP-S4-6 — denormalized-FK omission
      - AP-S5-5 — defensive "no surprise field exposure" guarantee

    Implementation per Round 3 #1: single set-equality assertion. If
    the ORM gains a column without explicit schema treatment, this
    test fails — surfacing the omission for explicit triage rather
    than silent under-exposure.
    """
    token, mapping_id = await _seed_abc_mapping_route(db_session, make_jwt)
    handler = _route_handler_with_addresses(
        addresses_body=[_addr_record("a-fexp", user="*", domain_default=True)],
    )
    _patch_netsapiens_transport(monkeypatch, handler)

    resp = await client.post(
        "/api/preflight-runs",
        json={"mapping_id": mapping_id},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 202, resp.text
    run_id = resp.json()["run_id"]
    get_resp = await client.get(
        f"/api/preflight-runs/{run_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert get_resp.status_code == 200
    body = get_resp.json()
    assert body["address_references"], "expected ≥1 reference row to inspect"
    ref = body["address_references"][0]
    assert set(ref.keys()) == _LOCKED_ADDRESS_REFERENCE_FIELDS, (
        f"schema drift: extra={set(ref.keys()) - _LOCKED_ADDRESS_REFERENCE_FIELDS} "
        f"missing={_LOCKED_ADDRESS_REFERENCE_FIELDS - set(ref.keys())}"
    )


async def test_get_run_response_serializes_all_5_scope_variants(
    client, db_session, make_jwt, fake_redis, monkeypatch
):
    """Section 1 D1 + §5.3 parametrize matrix exercised end-to-end at
    the API layer: a single run captures one address per scope variant
    and one user + one device referencing them, so the response carries
    exactly one reference row of each of the 5 scopes (domain, user,
    device, caller_id, orphan).

    Confirms the router serializes every scope value without coercion
    surprises and that the (reference_scope, referencing_entity_type,
    source_user_ext, source_device_id) tuple matches §5.3 row-by-row.
    """
    token, mapping_id = await _seed_abc_mapping_route(db_session, make_jwt)
    addresses_body = [
        _addr_record("a-domain", user="*", domain_default=True),
        _addr_record("a-userref", user="221"),
        _addr_record("a-devref", user="221"),
        _addr_record("a-caller", user="address_endpoint"),
        _addr_record("a-orphan", user="221"),
    ]
    handler = _route_handler_with_addresses(
        addresses_body=addresses_body,
        user_emergency_address_id="a-userref",
        user_devices_by_ext={"221": [_device_record("221c", "aabbccddeeff", "a-devref")]},
    )
    _patch_netsapiens_transport(monkeypatch, handler)

    resp = await client.post(
        "/api/preflight-runs",
        json={"mapping_id": mapping_id},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 202, resp.text
    run_id = resp.json()["run_id"]
    get_resp = await client.get(
        f"/api/preflight-runs/{run_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert get_resp.status_code == 200
    body = get_resp.json()
    refs = body["address_references"]
    by_scope = {r["reference_scope"]: r for r in refs}
    assert set(by_scope.keys()) == {"domain", "user", "device", "caller_id", "orphan"}, (
        f"scopes={sorted(by_scope.keys())}"
    )
    # Per §5.3 (reference_scope, referencing_entity_type, source_user_ext, source_device_id):
    assert (
        by_scope["domain"]["referencing_entity_type"],
        by_scope["domain"]["source_user_ext"],
        by_scope["domain"]["source_device_id"],
    ) == ("domain", None, None)
    assert (
        by_scope["user"]["referencing_entity_type"],
        by_scope["user"]["source_user_ext"],
        by_scope["user"]["source_device_id"],
    ) == ("user", "221", None)
    assert (
        by_scope["device"]["referencing_entity_type"],
        by_scope["device"]["source_user_ext"],
        by_scope["device"]["source_device_id"],
    ) == ("user_device", "221", "221c")
    assert (
        by_scope["caller_id"]["referencing_entity_type"],
        by_scope["caller_id"]["source_user_ext"],
        by_scope["caller_id"]["source_device_id"],
    ) == ("caller_id_endpoint", None, None)
    assert (
        by_scope["orphan"]["referencing_entity_type"],
        by_scope["orphan"]["source_user_ext"],
        by_scope["orphan"]["source_device_id"],
    ) == ("none", None, None)


async def test_get_run_response_empty_address_references_serializes_correctly(
    client, db_session, make_jwt, fake_redis, monkeypatch
):
    """When the capture yields zero references (no /addresses, no users
    or devices referencing E911), the response still serializes
    ``address_references`` as an empty list, not null or missing.
    Confirms the Field(default_factory=list) contract holds at the
    response layer.
    """
    token, mapping_id = await _seed_abc_mapping_route(db_session, make_jwt)
    handler = _route_handler_with_addresses(addresses_body=[])
    _patch_netsapiens_transport(monkeypatch, handler)

    resp = await client.post(
        "/api/preflight-runs",
        json={"mapping_id": mapping_id},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 202, resp.text
    run_id = resp.json()["run_id"]
    get_resp = await client.get(
        f"/api/preflight-runs/{run_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert get_resp.status_code == 200
    body = get_resp.json()
    assert body["address_references"] == []


async def test_address_references_schema_uses_from_attributes_orm_conversion(
    client, db_session, make_jwt, fake_redis, monkeypatch
):
    """Per §4.1: PreflightAddressReferenceSchema declares
    ConfigDict(from_attributes=True). Without it, model_validate against
    a SQLAlchemy ORM row in _detail_from_capture would raise a Pydantic
    ValidationError on attribute access. This test forces the conversion
    path by capturing a domain-default address (→ 1 reference row) and
    asserting the conversion produces a fully-shaped response object
    with non-null UUID id + ORM-derived created_at/updated_at.
    """
    token, mapping_id = await _seed_abc_mapping_route(db_session, make_jwt)
    handler = _route_handler_with_addresses(
        addresses_body=[_addr_record("a-fromattr", user="*", domain_default=True)],
    )
    _patch_netsapiens_transport(monkeypatch, handler)

    resp = await client.post(
        "/api/preflight-runs",
        json={"mapping_id": mapping_id},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 202, resp.text
    run_id = resp.json()["run_id"]
    get_resp = await client.get(
        f"/api/preflight-runs/{run_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert get_resp.status_code == 200
    body = get_resp.json()
    assert len(body["address_references"]) == 1
    ref = body["address_references"][0]
    # Round-trip ORM → schema indicators: UUID id present, timestamps
    # populated, source ids preserved verbatim.
    assert ref["id"]
    assert ref["preflight_address_id"]
    assert ref["created_at"]
    assert ref["updated_at"]
    assert ref["source_emergency_address_id"] == "a-fromattr"
    assert ref["reference_scope"] == "domain"


# ============================================================================
# Phase 2-iii.5 Step 9 / Category G — router schema tests for
# PreflightAutoAttendantMenuNodeSchema + auto_attendant_menu_nodes collection.
# ============================================================================

# Locked 25-field set per §4.1 — duplicated here so a drift between
# schema and test surfaces as a set-diff at assertion time.
_LOCKED_AA_MENU_NODE_FIELDS = {
    "id",
    "preflight_auto_attendant_id",
    "parent_auto_attendant_menu_node_id",
    "parent_option_key",
    "source_user_ext",
    "prompt_id",
    "time_frame",
    "depth",
    "flag_3digit_dial",
    "flag_4digit_dial",
    "flag_5digit_dial",
    "flag_no_key_press",
    "flag_unassigned_key_press",
    "audio_filename",
    "audio_duration_seconds",
    "audio_size_kilobytes",
    "audio_created_at",
    "audio_file_access_url",
    "audio_script_text",
    "audio_source",
    "tts_voice_id",
    "tts_language",
    "options",
    "created_at",
    "updated_at",
}


def _route_handler_with_auto_attendants(
    autoattendants_body=None,
    aa_detail_by_user_prompt=None,
):
    """Route-test handler variant that exposes the AA discovery list +
    individual menu-tree details. Mirrors _route_handler_with_addresses
    shape; all endpoints not strictly needed for Cat G are stubbed empty.
    """
    domain_body = {
        **load_fixture("domain_claude_com_mv.json"),
        "domain": "abcrefrigeration.com",
    }
    autoattendants_body = autoattendants_body if autoattendants_body is not None else []
    aa_detail_by_user_prompt = aa_detail_by_user_prompt or {}
    # Empty user list keeps the to-user uncaptured-user warning out of
    # the picture for assertion-shape simplicity.
    users_list: list[dict] = []
    user_detail_prefix = "/ns-api/v2/domains/abcrefrigeration.com/users/"

    def handler(req: httpx.Request) -> httpx.Response:
        p = req.url.path
        if p == "/ns-api/v2/tokens":
            return json_response({"access_token": "tok", "expires_in": 3600})
        if p == "/ns-api/v2/domains/abcrefrigeration.com":
            return json_response(domain_body)
        if p == "/ns-api/v2/domains/abcrefrigeration.com/addresses":
            return json_response([])
        if p == "/ns-api/v2/domains/abcrefrigeration.com/timeframes":
            return json_response([])
        if p == "/ns-api/v2/domains/abcrefrigeration.com/phonenumbers":
            return json_response([])
        if p == (
            "/ns-api/v2/domains/abcrefrigeration.com/dialplans/abcrefrigeration.com/dialrules"
        ):
            return json_response([])
        if p == "/ns-api/v2/domains/abcrefrigeration.com/users":
            return json_response(users_list)
        if p == "/ns-api/v2/domains/abcrefrigeration.com/autoattendants":
            return json_response(autoattendants_body)
        if p == "/ns-api/v2/domains/abcrefrigeration.com/callqueues":
            return json_response([])
        if p == "/ns-api/v2/domains/abcrefrigeration.com/agents":
            return json_response([])
        if p == "/ns-api/v2/domains/abcrefrigeration.com/phones":
            return json_response([])
        if p.startswith(user_detail_prefix):
            tail = p[len(user_detail_prefix) :]
            if tail.endswith("/answerrules"):
                return json_response([])
            if tail.endswith("/devices"):
                return json_response([])
            if "/autoattendants/" in tail:
                # Phase 2-iii.5: AA menu-tree detail fetch.
                aa_key = tail.replace("/autoattendants/", "/")
                if aa_key in aa_detail_by_user_prompt:
                    return json_response(aa_detail_by_user_prompt[aa_key])
                return error_response(404)
            return json_response({})
        return error_response(500)

    return handler


async def test_get_run_response_includes_auto_attendant_menu_nodes_key(
    client, db_session, make_jwt, fake_redis, monkeypatch
):
    """§4.2: PreflightRunDetail gains an ``auto_attendant_menu_nodes``
    top-level field. The key must be present on every run response —
    even when the underlying collection is empty (the default per the
    Field(default_factory=list) declaration).
    """
    token, mapping_id = await _seed_abc_mapping_route(db_session, make_jwt)
    handler = _route_handler_with_auto_attendants()
    _patch_netsapiens_transport(monkeypatch, handler)

    resp = await client.post(
        "/api/preflight-runs",
        json={"mapping_id": mapping_id},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 202, resp.text
    run_id = resp.json()["run_id"]
    get_resp = await client.get(
        f"/api/preflight-runs/{run_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert get_resp.status_code == 200
    body = get_resp.json()
    assert "auto_attendant_menu_nodes" in body


async def test_auto_attendant_menu_nodes_schema_field_exposure_audit(
    client, db_session, make_jwt, fake_redis, monkeypatch
):
    """§4.1 LOCKED + §5.1 Cat G: PreflightAutoAttendantMenuNodeSchema
    exposes EXACTLY 25 fields and OMITS the 5 non-exposed columns
    (tenant_id, preflight_run_id, preflight_domain_id, raw_response,
    captured_at).

    Dual-concern coverage:
      - AP-S4-6 — denormalized-FK + audit-blob omission
      - AP-S5-5 — defensive 'no surprise field exposure' guarantee

    If the ORM gains a column without explicit schema treatment, this
    test fails — surfacing the omission for explicit triage rather
    than silent under-exposure.
    """
    token, mapping_id = await _seed_abc_mapping_route(db_session, make_jwt)
    handler = _route_handler_with_auto_attendants(
        autoattendants_body=load_fixture("autoattendants_abcrefrigeration_com.json"),
        aa_detail_by_user_prompt={
            "2000/Prompt_200001": load_fixture("auto_attendant_detail_abcref.json"),
        },
    )
    _patch_netsapiens_transport(monkeypatch, handler)

    resp = await client.post(
        "/api/preflight-runs",
        json={"mapping_id": mapping_id},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 202, resp.text
    run_id = resp.json()["run_id"]
    get_resp = await client.get(
        f"/api/preflight-runs/{run_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert get_resp.status_code == 200
    body = get_resp.json()
    assert body["auto_attendant_menu_nodes"], "expected ≥1 menu node to inspect"
    node = body["auto_attendant_menu_nodes"][0]
    assert set(node.keys()) == _LOCKED_AA_MENU_NODE_FIELDS, (
        f"schema drift: extra={set(node.keys()) - _LOCKED_AA_MENU_NODE_FIELDS} "
        f"missing={_LOCKED_AA_MENU_NODE_FIELDS - set(node.keys())}"
    )


async def test_auto_attendant_menu_nodes_serializes_full_abc_fixture(
    client, db_session, make_jwt, fake_redis, monkeypatch
):
    """End-to-end serialization of the abc Q2 fixture: 1-level AA →
    1 menu node row → 25 populated fields surface through the response.
    Verifies the canonical capture chain (Pydantic → ORM → response).
    """
    token, mapping_id = await _seed_abc_mapping_route(db_session, make_jwt)
    handler = _route_handler_with_auto_attendants(
        autoattendants_body=load_fixture("autoattendants_abcrefrigeration_com.json"),
        aa_detail_by_user_prompt={
            "2000/Prompt_200001": load_fixture("auto_attendant_detail_abcref.json"),
        },
    )
    _patch_netsapiens_transport(monkeypatch, handler)

    resp = await client.post(
        "/api/preflight-runs",
        json={"mapping_id": mapping_id},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 202, resp.text
    run_id = resp.json()["run_id"]
    get_resp = await client.get(
        f"/api/preflight-runs/{run_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert get_resp.status_code == 200
    body = get_resp.json()
    nodes = body["auto_attendant_menu_nodes"]
    assert len(nodes) == 1
    node = nodes[0]
    # Identity
    assert node["source_user_ext"] == "2000"
    assert node["prompt_id"] == "Prompt_200001"
    assert node["time_frame"] == "*"
    assert node["depth"] == 0
    assert node["parent_auto_attendant_menu_node_id"] is None
    assert node["parent_option_key"] is None
    # Behavior flags lifted from the auto-attendant block
    assert node["flag_3digit_dial"] == "yes"
    assert node["flag_no_key_press"] == "repeat"
    # Audio sub-model flattened to typed columns
    assert node["audio_filename"] == "greeting-200001.wav"
    assert node["audio_size_kilobytes"] == "256.14 KB"
    assert node["audio_duration_seconds"] == 33
    # 8 options (option-0 through option-7) per Q2 fixture
    assert set(node["options"].keys()) == {f"option-{i}" for i in range(8)}
    # Sentinel option-7 routes via SIP URI placeholder
    assert node["options"]["option-7"]["destination-user"] == "[*]"
    assert node["options"]["option-7"]["destination-application"].startswith("sip:")
    # FK back to the AA discovery row + timestamps
    assert node["preflight_auto_attendant_id"]
    assert node["id"]
    assert node["created_at"]
    assert node["updated_at"]


async def test_auto_attendant_menu_nodes_empty_serializes_correctly(
    client, db_session, make_jwt, fake_redis, monkeypatch
):
    """When the capture yields zero menu nodes (no AAs in the domain,
    or all AAs hit S3-M1 nullability guard / SOFT STOP), the response
    still serializes ``auto_attendant_menu_nodes`` as ``[]`` — never
    null or missing. Confirms Field(default_factory=list) contract.
    """
    token, mapping_id = await _seed_abc_mapping_route(db_session, make_jwt)
    handler = _route_handler_with_auto_attendants(autoattendants_body=[])
    _patch_netsapiens_transport(monkeypatch, handler)

    resp = await client.post(
        "/api/preflight-runs",
        json={"mapping_id": mapping_id},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 202, resp.text
    run_id = resp.json()["run_id"]
    get_resp = await client.get(
        f"/api/preflight-runs/{run_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert get_resp.status_code == 200
    body = get_resp.json()
    assert body["auto_attendant_menu_nodes"] == []


async def test_auto_attendant_menu_nodes_schema_uses_from_attributes_orm_conversion(
    client, db_session, make_jwt, fake_redis, monkeypatch
):
    """§4.1: PreflightAutoAttendantMenuNodeSchema declares
    ConfigDict(from_attributes=True). Without it, model_validate against
    a SQLAlchemy ORM row in _detail_from_capture would raise a Pydantic
    ValidationError on attribute access. This test forces the conversion
    path by capturing one menu node and asserting the conversion
    produces a fully-shaped response object with non-null UUID id +
    ORM-derived created_at/updated_at + JSONB options round-trip.
    """
    token, mapping_id = await _seed_abc_mapping_route(db_session, make_jwt)
    handler = _route_handler_with_auto_attendants(
        autoattendants_body=load_fixture("autoattendants_abcrefrigeration_com.json"),
        aa_detail_by_user_prompt={
            "2000/Prompt_200001": load_fixture("auto_attendant_detail_abcref.json"),
        },
    )
    _patch_netsapiens_transport(monkeypatch, handler)

    resp = await client.post(
        "/api/preflight-runs",
        json={"mapping_id": mapping_id},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 202, resp.text
    run_id = resp.json()["run_id"]
    get_resp = await client.get(
        f"/api/preflight-runs/{run_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert get_resp.status_code == 200
    body = get_resp.json()
    assert len(body["auto_attendant_menu_nodes"]) == 1
    node = body["auto_attendant_menu_nodes"][0]
    # Round-trip ORM → schema indicators: UUID id, timestamps populated,
    # JSONB options dict survived serialization, integer depth coerced.
    assert node["id"]
    assert node["preflight_auto_attendant_id"]
    assert node["created_at"]
    assert node["updated_at"]
    assert isinstance(node["options"], dict)
    assert node["depth"] == 0


# ─────────────────────────────────────────────────────────────────────────────
# Cat D — POST /api/preflight-runs: async endpoint contract
# ─────────────────────────────────────────────────────────────────────────────
# Verify the route's immediate behaviour independently of what the Celery
# task does after the 202 is returned:
#   • 202 response schema (run_id UUID string + status="pending")
#   • run_id resolves to a real row accessible via GET
#   • 422 for structurally invalid request bodies
#   • each POST mints a fresh run_id (no server-side deduplication)
#   • tenant isolation: run created by tenant A is 404 for tenant B
#
# 404 (unknown mapping) and 400 (missing credential) pre-task validation is
# covered by the existing test_post_preflight_404_when_mapping_missing and
# test_post_preflight_400_when_mapping_has_no_credential tests above.
# ─────────────────────────────────────────────────────────────────────────────


async def test_post_catd_202_response_schema(client, db_session, make_jwt, monkeypatch):
    """202 body contains exactly {run_id, status} with status='pending'.

    Transport returns 401 so the Celery task fails after the route responds,
    confirming the schema reflects the pre-task snapshot.
    """
    from uuid import UUID as _UUID

    tid, uid, token = await seed_tenant_user(db_session, make_jwt)
    _, mapping_id = await _seed_mapping_with_credential(db_session, tid, uid)

    _patch_netsapiens_transport(
        monkeypatch, lambda req: error_response(401, code=401, message="rejected")
    )

    resp = await client.post(
        "/api/preflight-runs",
        json={"mapping_id": str(mapping_id)},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 202
    body = resp.json()
    assert set(body.keys()) == {"run_id", "status"}, f"unexpected keys: {body.keys()}"
    assert body["status"] == "pending"
    _UUID(body["run_id"])  # raises ValueError if not a valid UUID


async def test_post_catd_run_id_resolves_via_get(client, db_session, make_jwt, monkeypatch):
    """The run_id returned in the 202 body matches the row returned by GET /{run_id}.

    Confirms the route commits the pending row before enqueueing the task,
    so it is durably persisted regardless of task outcome.
    """
    tid, uid, token = await seed_tenant_user(db_session, make_jwt)
    _, mapping_id = await _seed_mapping_with_credential(db_session, tid, uid)

    _patch_netsapiens_transport(
        monkeypatch, lambda req: error_response(401, code=401, message="rejected")
    )

    resp = await client.post(
        "/api/preflight-runs",
        json={"mapping_id": str(mapping_id)},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 202
    run_id = resp.json()["run_id"]

    get_resp = await client.get(
        f"/api/preflight-runs/{run_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert get_resp.status_code == 200
    assert get_resp.json()["id"] == run_id


async def test_post_catd_422_for_non_uuid_mapping_id(client, db_session, make_jwt):
    """Pydantic rejects a mapping_id value that is not a valid UUID string."""
    _, _uid, token = await seed_tenant_user(db_session, make_jwt)
    resp = await client.post(
        "/api/preflight-runs",
        json={"mapping_id": "not-a-uuid"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 422


async def test_post_catd_422_for_missing_mapping_id_field(client, db_session, make_jwt):
    """Pydantic rejects a request body that omits the required mapping_id field."""
    _, _uid, token = await seed_tenant_user(db_session, make_jwt)
    resp = await client.post(
        "/api/preflight-runs",
        json={},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 422


async def test_post_catd_each_call_creates_a_distinct_run(
    client, db_session, make_jwt, monkeypatch
):
    """Two POSTs with the same mapping_id produce two different run_ids.

    The endpoint never deduplicates: each invocation triggers a fresh
    create_pending_run + Celery task.
    """
    tid, uid, token = await seed_tenant_user(db_session, make_jwt)
    _, mapping_id = await _seed_mapping_with_credential(db_session, tid, uid)

    _patch_netsapiens_transport(
        monkeypatch, lambda req: error_response(401, code=401, message="rejected")
    )

    r1 = await client.post(
        "/api/preflight-runs",
        json={"mapping_id": str(mapping_id)},
        headers={"Authorization": f"Bearer {token}"},
    )
    r2 = await client.post(
        "/api/preflight-runs",
        json={"mapping_id": str(mapping_id)},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r1.status_code == 202
    assert r2.status_code == 202
    assert r1.json()["run_id"] != r2.json()["run_id"]


async def test_post_catd_run_invisible_to_other_tenant(client, db_session, make_jwt, monkeypatch):
    """A run created by tenant A is 404 when accessed by tenant B.

    Confirms preflight_runs are tenant-scoped at the GET level.
    """
    tid_a, uid_a, token_a = await seed_tenant_user(db_session, make_jwt)
    _, mapping_id = await _seed_mapping_with_credential(db_session, tid_a, uid_a)

    _patch_netsapiens_transport(
        monkeypatch, lambda req: error_response(401, code=401, message="rejected")
    )

    resp = await client.post(
        "/api/preflight-runs",
        json={"mapping_id": str(mapping_id)},
        headers={"Authorization": f"Bearer {token_a}"},
    )
    assert resp.status_code == 202
    run_id = resp.json()["run_id"]

    _tid_b, _uid_b, token_b = await seed_tenant_user(db_session, make_jwt)
    get_resp = await client.get(
        f"/api/preflight-runs/{run_id}",
        headers={"Authorization": f"Bearer {token_b}"},
    )
    assert get_resp.status_code == 404
