"""Integration tests for the domain mappings router."""

from __future__ import annotations

from uuid import UUID, uuid4

from sqlalchemy import select, text

from app.db.tenant_context import current_tenant_id_var
from app.models.audit_log import AuditLog
from app.models.domain_mapping import DomainMapping
from tests.helpers import seed_admin_user_with_jwt, seed_tenant_user


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _create_body(
    *,
    source_domain: str = "acme.example.com",
    destination_domain: str | None = None,
    same_domain_name: bool = True,
    postscript_strategy: str = "keep",
    source_postscript: str | None = None,
    destination_postscript: str | None = None,
    notes: str | None = None,
) -> dict:
    return {
        "source_domain": source_domain,
        "destination_domain": destination_domain or source_domain,
        "same_domain_name": same_domain_name,
        "postscript_strategy": postscript_strategy,
        "source_postscript": source_postscript,
        "destination_postscript": destination_postscript,
        "notes": notes,
    }


# ----- GET list / single ------------------------------------------------------


async def test_get_list_returns_200_empty(client, make_jwt, db_session):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    resp = await client.get("/api/mappings", headers=_auth(token))
    assert resp.status_code == 200
    assert resp.json() == []


async def test_get_list_returns_alphabetical(client, make_jwt, db_session):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    for src in ("c.example.com", "a.example.com", "b.example.com"):
        await client.post(
            "/api/mappings", headers=_auth(token), json=_create_body(source_domain=src)
        )
    resp = await client.get("/api/mappings", headers=_auth(token))
    assert [m["source_domain"] for m in resp.json()] == [
        "a.example.com",
        "b.example.com",
        "c.example.com",
    ]


async def test_get_single_returns_200(client, make_jwt, db_session):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    created = (await client.post("/api/mappings", headers=_auth(token), json=_create_body())).json()
    cid = created["id"]
    resp = await client.get(f"/api/mappings/{cid}", headers=_auth(token))
    assert resp.status_code == 200
    assert resp.json()["id"] == cid


async def test_get_single_404_for_missing(client, make_jwt, db_session):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    resp = await client.get(f"/api/mappings/{uuid4()}", headers=_auth(token))
    assert resp.status_code == 404


async def test_get_single_404_after_delete(client, make_jwt, db_session):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    created = (await client.post("/api/mappings", headers=_auth(token), json=_create_body())).json()
    cid = created["id"]
    await client.delete(f"/api/mappings/{cid}", headers=_auth(token))
    resp = await client.get(f"/api/mappings/{cid}", headers=_auth(token))
    assert resp.status_code == 404


# ----- POST create ------------------------------------------------------------


async def test_post_create_201_with_response_shape(client, make_jwt, db_session):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    resp = await client.post("/api/mappings", headers=_auth(token), json=_create_body())
    assert resp.status_code == 201, resp.text
    body = resp.json()
    for key in (
        "id",
        "source_domain",
        "destination_domain",
        "same_domain_name",
        "postscript_strategy",
        "source_postscript",
        "destination_postscript",
        "notes",
        "created_by_user_id",
        "created_at",
        "updated_at",
    ):
        assert key in body
    assert "deleted_at" not in body
    assert "tenant_id" not in body


async def test_post_create_422_on_unknown_field(client, make_jwt, db_session):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    body = _create_body()
    body["extra_unknown"] = "x"
    resp = await client.post("/api/mappings", headers=_auth(token), json=body)
    assert resp.status_code == 422


async def test_post_create_422_when_override_missing_destination(client, make_jwt, db_session):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    body = _create_body(
        postscript_strategy="override",
        destination_postscript=None,
    )
    resp = await client.post("/api/mappings", headers=_auth(token), json=body)
    assert resp.status_code == 422
    assert "destination_postscript" in resp.text


async def test_post_create_422_on_duplicate_source(client, make_jwt, db_session):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    body = _create_body(source_domain="dup.example.com")
    first = await client.post("/api/mappings", headers=_auth(token), json=body)
    assert first.status_code == 201
    second = await client.post("/api/mappings", headers=_auth(token), json=body)
    assert second.status_code == 422
    assert "already exists" in second.text


async def test_post_create_keep_strategy_no_destination_postscript_ok(client, make_jwt, db_session):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    resp = await client.post(
        "/api/mappings",
        headers=_auth(token),
        json=_create_body(postscript_strategy="keep", destination_postscript=None),
    )
    assert resp.status_code == 201


async def test_post_create_same_domain_true_normalizes_destination(client, make_jwt, db_session):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    body = _create_body(
        source_domain="acme.example.com",
        destination_domain="will-be-ignored.example.com",
        same_domain_name=True,
    )
    resp = await client.post("/api/mappings", headers=_auth(token), json=body)
    assert resp.status_code == 201
    assert resp.json()["destination_domain"] == "acme.example.com"


# ----- PATCH ------------------------------------------------------------------


async def test_patch_updates_partial(client, make_jwt, db_session):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    created = (
        await client.post(
            "/api/mappings",
            headers=_auth(token),
            json=_create_body(notes="original"),
        )
    ).json()
    cid = created["id"]
    resp = await client.patch(
        f"/api/mappings/{cid}",
        headers=_auth(token),
        json={"notes": "changed"},
    )
    assert resp.status_code == 200
    assert resp.json()["notes"] == "changed"
    assert resp.json()["source_domain"] == created["source_domain"]


async def test_patch_404_for_missing(client, make_jwt, db_session):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    resp = await client.patch(
        f"/api/mappings/{uuid4()}",
        headers=_auth(token),
        json={"notes": "x"},
    )
    assert resp.status_code == 404


async def test_patch_422_when_switching_to_override_without_destination(
    client, make_jwt, db_session
):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    created = (await client.post("/api/mappings", headers=_auth(token), json=_create_body())).json()
    cid = created["id"]
    resp = await client.patch(
        f"/api/mappings/{cid}",
        headers=_auth(token),
        json={"postscript_strategy": "override"},
    )
    assert resp.status_code == 422
    assert "destination_postscript" in resp.text


async def test_patch_422_unknown_field(client, make_jwt, db_session):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    created = (await client.post("/api/mappings", headers=_auth(token), json=_create_body())).json()
    cid = created["id"]
    resp = await client.patch(f"/api/mappings/{cid}", headers=_auth(token), json={"bogus": "x"})
    assert resp.status_code == 422


async def test_patch_explicit_null_clears_nullable_field(client, make_jwt, db_session):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    created = (
        await client.post(
            "/api/mappings",
            headers=_auth(token),
            json=_create_body(notes="will-be-cleared"),
        )
    ).json()
    cid = created["id"]
    resp = await client.patch(f"/api/mappings/{cid}", headers=_auth(token), json={"notes": None})
    assert resp.status_code == 200
    assert resp.json()["notes"] is None


async def test_patch_explicit_null_on_non_nullable_returns_422(client, make_jwt, db_session):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    created = (await client.post("/api/mappings", headers=_auth(token), json=_create_body())).json()
    cid = created["id"]
    resp = await client.patch(
        f"/api/mappings/{cid}",
        headers=_auth(token),
        json={"source_domain": None},
    )
    # Pydantic min_length=1 catches `null` before the service-layer null check
    # because str | None with min_length validates against the str variant.
    # Either way, the route returns 422.
    assert resp.status_code == 422


# ----- DELETE -----------------------------------------------------------------


async def test_delete_returns_204(client, make_jwt, db_session):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    created = (await client.post("/api/mappings", headers=_auth(token), json=_create_body())).json()
    cid = created["id"]
    resp = await client.delete(f"/api/mappings/{cid}", headers=_auth(token))
    assert resp.status_code == 204


async def test_delete_then_get_returns_404(client, make_jwt, db_session):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    created = (await client.post("/api/mappings", headers=_auth(token), json=_create_body())).json()
    cid = created["id"]
    await client.delete(f"/api/mappings/{cid}", headers=_auth(token))
    resp = await client.get(f"/api/mappings/{cid}", headers=_auth(token))
    assert resp.status_code == 404


async def test_delete_already_deleted_returns_404(client, make_jwt, db_session):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    created = (await client.post("/api/mappings", headers=_auth(token), json=_create_body())).json()
    cid = created["id"]
    await client.delete(f"/api/mappings/{cid}", headers=_auth(token))
    resp = await client.delete(f"/api/mappings/{cid}", headers=_auth(token))
    assert resp.status_code == 404


# ----- auth -------------------------------------------------------------------


async def test_get_list_401_without_auth(client):
    resp = await client.get("/api/mappings")
    assert resp.status_code == 401


async def test_post_create_401_without_auth(client):
    resp = await client.post("/api/mappings", json=_create_body())
    assert resp.status_code == 401


async def test_patch_401_without_auth(client):
    resp = await client.patch(f"/api/mappings/{uuid4()}", json={"notes": "x"})
    assert resp.status_code == 401


async def test_delete_401_without_auth(client):
    resp = await client.delete(f"/api/mappings/{uuid4()}")
    assert resp.status_code == 401


async def test_get_list_403_for_uponai_admin(client, make_jwt, db_session):
    _, token = await seed_admin_user_with_jwt(db_session, make_jwt)
    resp = await client.get("/api/mappings", headers=_auth(token))
    assert resp.status_code == 403


async def test_post_create_403_for_uponai_admin(client, make_jwt, db_session):
    _, token = await seed_admin_user_with_jwt(db_session, make_jwt)
    resp = await client.post("/api/mappings", headers=_auth(token), json=_create_body())
    assert resp.status_code == 403


# ----- cross-tenant isolation -------------------------------------------------


async def test_cross_tenant_get_returns_404(client, make_jwt, db_session):
    _, _, token_a = await seed_tenant_user(
        db_session, make_jwt, slug=f"iso-get-a-{uuid4().hex[:6]}"
    )
    created = (
        await client.post("/api/mappings", headers=_auth(token_a), json=_create_body())
    ).json()
    cid = created["id"]
    _, _, token_b = await seed_tenant_user(
        db_session, make_jwt, slug=f"iso-get-b-{uuid4().hex[:6]}"
    )
    resp = await client.get(f"/api/mappings/{cid}", headers=_auth(token_b))
    assert resp.status_code == 404


async def test_cross_tenant_patch_returns_404(client, make_jwt, db_session):
    _, _, token_a = await seed_tenant_user(
        db_session, make_jwt, slug=f"iso-patch-a-{uuid4().hex[:6]}"
    )
    created = (
        await client.post("/api/mappings", headers=_auth(token_a), json=_create_body())
    ).json()
    cid = created["id"]
    _, _, token_b = await seed_tenant_user(
        db_session, make_jwt, slug=f"iso-patch-b-{uuid4().hex[:6]}"
    )
    resp = await client.patch(f"/api/mappings/{cid}", headers=_auth(token_b), json={"notes": "x"})
    assert resp.status_code == 404


async def test_cross_tenant_delete_returns_404(client, make_jwt, db_session):
    _, _, token_a = await seed_tenant_user(
        db_session, make_jwt, slug=f"iso-del-a-{uuid4().hex[:6]}"
    )
    created = (
        await client.post("/api/mappings", headers=_auth(token_a), json=_create_body())
    ).json()
    cid = created["id"]
    _, _, token_b = await seed_tenant_user(
        db_session, make_jwt, slug=f"iso-del-b-{uuid4().hex[:6]}"
    )
    resp = await client.delete(f"/api/mappings/{cid}", headers=_auth(token_b))
    assert resp.status_code == 404


async def test_cross_tenant_list_returns_empty(client, make_jwt, db_session):
    _, _, token_a = await seed_tenant_user(
        db_session, make_jwt, slug=f"iso-list-a-{uuid4().hex[:6]}"
    )
    await client.post("/api/mappings", headers=_auth(token_a), json=_create_body())
    _, _, token_b = await seed_tenant_user(
        db_session, make_jwt, slug=f"iso-list-b-{uuid4().hex[:6]}"
    )
    resp = await client.get("/api/mappings", headers=_auth(token_b))
    assert resp.status_code == 200
    assert resp.json() == []


# ----- audit row assertions ---------------------------------------------------


async def test_audit_row_present_after_create(client, make_jwt, db_session):
    tid, uid, token = await seed_tenant_user(db_session, make_jwt)
    created = (await client.post("/api/mappings", headers=_auth(token), json=_create_body())).json()
    cid = UUID(created["id"])

    current_tenant_id_var.set(tid)
    rows = list(
        await db_session.scalars(
            select(AuditLog).where(
                AuditLog.target_id == cid,
                AuditLog.action == "domain_mapping.created",
            )
        )
    )
    assert len(rows) == 1
    assert rows[0].actor_user_id == uid
    assert rows[0].before_value is None
    assert rows[0].after_value["source_domain"] == created["source_domain"]


async def test_audit_row_present_after_update(client, make_jwt, db_session):
    tid, _, token = await seed_tenant_user(db_session, make_jwt)
    created = (await client.post("/api/mappings", headers=_auth(token), json=_create_body())).json()
    cid = UUID(created["id"])
    await client.patch(f"/api/mappings/{cid}", headers=_auth(token), json={"notes": "new"})

    current_tenant_id_var.set(tid)
    rows = list(
        await db_session.scalars(
            select(AuditLog).where(
                AuditLog.target_id == cid,
                AuditLog.action == "domain_mapping.updated",
            )
        )
    )
    assert len(rows) == 1
    assert rows[0].audit_metadata == {"changed_fields": ["notes"]}


async def test_audit_row_present_after_delete(client, make_jwt, db_session):
    tid, _, token = await seed_tenant_user(db_session, make_jwt)
    created = (await client.post("/api/mappings", headers=_auth(token), json=_create_body())).json()
    cid = UUID(created["id"])
    await client.delete(f"/api/mappings/{cid}", headers=_auth(token))

    current_tenant_id_var.set(tid)
    rows = list(
        await db_session.scalars(
            select(AuditLog).where(
                AuditLog.target_id == cid,
                AuditLog.action == "domain_mapping.deleted",
            )
        )
    )
    assert len(rows) == 1
    assert rows[0].before_value["source_domain"] == created["source_domain"]
    assert "deleted_at" in rows[0].after_value


async def test_no_audit_row_for_noop_patch(client, make_jwt, db_session):
    tid, _, token = await seed_tenant_user(db_session, make_jwt)
    created = (
        await client.post(
            "/api/mappings",
            headers=_auth(token),
            json=_create_body(notes="same"),
        )
    ).json()
    cid = UUID(created["id"])
    await client.patch(f"/api/mappings/{cid}", headers=_auth(token), json={"notes": "same"})

    current_tenant_id_var.set(tid)
    rows = list(
        await db_session.scalars(
            select(AuditLog).where(
                AuditLog.target_id == cid,
                AuditLog.action == "domain_mapping.updated",
            )
        )
    )
    assert rows == []


# ----- PATCH destination_credential_id linking --------------------------------


async def _seed_credential(db_session, tenant_id, user_id, *, role: str) -> UUID:
    """Insert a platform_credentials row, commit so the route session sees it."""
    cred_id = uuid4()
    await db_session.execute(
        text(
            """
            INSERT INTO platform_credentials
              (id, tenant_id, label, role, base_url, auth_method,
               encrypted_dek, encrypted_payload, iv, auth_tag,
               created_by_user_id)
            VALUES (:id, :tid, :label, :role,
                    'https://portal.example.com/ns-api/v2',
                    'oauth2_password_grant',
                    :blob, :blob, :iv, :tag, :uid)
            """
        ),
        {
            "id": cred_id,
            "tid": tenant_id,
            "label": f"{role}-cred",
            "role": role,
            "blob": b"x" * 16,
            "iv": b"x" * 12,
            "tag": b"x" * 16,
            "uid": user_id,
        },
    )
    await db_session.commit()
    return cred_id


async def test_patch_mapping_links_destination_credential(client, make_jwt, db_session):
    tid, uid, token = await seed_tenant_user(db_session, make_jwt)
    created = (await client.post("/api/mappings", headers=_auth(token), json=_create_body())).json()
    cid = created["id"]
    assert created["destination_credential_id"] is None

    cred_id = await _seed_credential(db_session, tid, uid, role="destination")
    resp = await client.patch(
        f"/api/mappings/{cid}",
        headers=_auth(token),
        json={"destination_credential_id": str(cred_id)},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["destination_credential_id"] == str(cred_id)

    current_tenant_id_var.set(tid)
    row = await db_session.scalar(select(DomainMapping).where(DomainMapping.id == UUID(cid)))
    assert row.destination_credential_id == cred_id


async def test_patch_mapping_rejects_source_role_credential(client, make_jwt, db_session):
    tid, uid, token = await seed_tenant_user(db_session, make_jwt)
    created = (await client.post("/api/mappings", headers=_auth(token), json=_create_body())).json()
    cid = created["id"]

    cred_id = await _seed_credential(db_session, tid, uid, role="source")
    resp = await client.patch(
        f"/api/mappings/{cid}",
        headers=_auth(token),
        json={"destination_credential_id": str(cred_id)},
    )
    assert resp.status_code == 422, resp.text
