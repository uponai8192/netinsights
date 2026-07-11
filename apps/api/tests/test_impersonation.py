"""Phase 1.7.1 — Admin impersonation: X-Acting-Tenant header behavior.

Three security invariants under test (load-bearing for this phase):

1. ONLY uponai_admin may impersonate. A tenant_user sending the header
   is a privilege-escalation attempt and must hard-403. This is the
   critical negative test the brief calls out by name.
2. Audit rows recorded while impersonating MUST carry both the real
   admin actor (actor_user_id / actor_role='uponai_admin') AND the
   impersonated tenant (tenant_id), plus the explicit
   audit_metadata.impersonated_via_admin=true marker.
3. The target tenant must exist, not be soft-deleted, and have
   status='active'. Suspended/archived/missing/deleted → reject.

Probe endpoint for "did the impersonation take effect?" is
POST /api/mappings — it's tenant-scoped (so admin-without-impersonation
gets 403 from require_role('tenant_user')) and it writes an audit row
we can assert on. GET /api/admin/tenants tests the selector endpoint
separately.

Tenant fixtures inserted via SQL set status='active' by default (column
default 'active' per migration). Inactive variants override.
"""

from __future__ import annotations

from uuid import UUID, uuid4

from sqlalchemy import select, text

from app.db.tenant_context import current_tenant_id_var
from app.models.audit_log import AuditLog
from app.models.domain_mapping import DomainMapping
from tests.helpers import seed_admin_user_with_jwt, seed_tenant, seed_tenant_user


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _impersonate(token: str, tenant_id: UUID | str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "X-Acting-Tenant": str(tenant_id)}


_MAPPING_BODY = {
    "source_domain": "example.com",
    "destination_domain": "example.com",
    "same_domain_name": True,
    "postscript_strategy": "keep",
}


async def _seed_tenant_with_status(db_session, *, status: str = "active") -> UUID:
    """Insert a tenant with an explicit status. Helpers.seed_tenant uses
    the default ('active'); this variant lets us test the suspended /
    archived rejection paths."""
    tid = uuid4()
    await db_session.execute(
        text("INSERT INTO tenants (id, name, slug, status) VALUES (:id, :name, :slug, :status)"),
        {
            "id": tid,
            "name": f"Tenant-{status}-{uuid4().hex[:6]}",
            "slug": f"t-{status}-{uuid4().hex[:6]}",
            "status": status,
        },
    )
    await db_session.commit()
    return tid


async def _soft_delete_tenant(db_session, tenant_id: UUID) -> None:
    await db_session.execute(
        text("UPDATE tenants SET deleted_at = now() WHERE id = :id"),
        {"id": tenant_id},
    )
    await db_session.commit()


# ----- positive: admin can impersonate active tenant + see scoped data -------


async def test_admin_with_valid_header_can_create_in_impersonated_tenant(
    client, db_session, make_jwt
):
    """Happy path: admin impersonates an active tenant and a tenant-scoped
    POST succeeds. Without the header the same call 403s
    (require_role('tenant_user')) — separately tested below."""
    _admin_uid, admin_token = await seed_admin_user_with_jwt(db_session, make_jwt)
    target_tid = await seed_tenant(db_session, slug=f"target-{uuid4().hex[:6]}")
    await db_session.commit()

    resp = await client.post(
        "/api/mappings",
        headers=_impersonate(admin_token, target_tid),
        json=_MAPPING_BODY,
    )

    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["source_domain"] == "example.com"

    # The created mapping must live in the IMPERSONATED tenant, not in
    # any other scope. Verify via direct lookup bypassing scoping.
    current_tenant_id_var.set(target_tid)
    row = await db_session.scalar(
        select(DomainMapping).where(DomainMapping.source_domain == "example.com")
    )
    assert row is not None
    assert row.tenant_id == target_tid


async def test_admin_without_header_still_403_on_tenant_route(client, db_session, make_jwt):
    """Today's behavior preserved: admin without an impersonation header
    cannot reach tenant-scoped routes. This is the safety default —
    impersonation is opt-in per-request."""
    _admin_uid, admin_token = await seed_admin_user_with_jwt(db_session, make_jwt)

    resp = await client.post("/api/mappings", headers=_auth(admin_token), json=_MAPPING_BODY)
    assert resp.status_code == 403, resp.text


# ----- audit integrity: actor + tenant + marker recorded together ------------


async def test_audit_row_records_real_admin_actor_and_impersonated_tenant(
    client, db_session, make_jwt
):
    """The phase's load-bearing audit assertion. After an impersonated
    write, the audit_log row carries:
      - actor_user_id = real admin
      - actor_role = 'uponai_admin' (NOT 'tenant_user')
      - tenant_id = impersonated tenant
      - audit_metadata.impersonated_via_admin = true
    The actor_role snapshot + tenant_id IS NOT NULL is structurally
    distinguishable from non-impersonation events even without the
    JSONB marker; the marker is explicit reinforcement."""
    admin_uid, admin_token = await seed_admin_user_with_jwt(db_session, make_jwt)
    target_tid = await seed_tenant(db_session, slug=f"target-{uuid4().hex[:6]}")
    await db_session.commit()

    resp = await client.post(
        "/api/mappings",
        headers=_impersonate(admin_token, target_tid),
        json=_MAPPING_BODY,
    )
    assert resp.status_code == 201, resp.text
    mapping_id = UUID(resp.json()["id"])

    current_tenant_id_var.set(target_tid)
    audit = await db_session.scalar(
        select(AuditLog).where(
            AuditLog.target_id == mapping_id,
            AuditLog.action == "domain_mapping.created",
        )
    )
    assert audit is not None
    assert audit.actor_user_id == admin_uid
    assert audit.actor_role == "uponai_admin"
    assert audit.tenant_id == target_tid
    assert audit.audit_metadata.get("impersonated_via_admin") is True


async def test_audit_row_for_non_impersonated_write_has_no_marker(client, db_session, make_jwt):
    """Negative-space coverage of the marker — a normal tenant_user
    write must NOT carry impersonated_via_admin: true. Otherwise the
    marker can't be trusted to filter impersonation events later."""
    tid, _uid, token = await seed_tenant_user(db_session, make_jwt)

    resp = await client.post("/api/mappings", headers=_auth(token), json=_MAPPING_BODY)
    assert resp.status_code == 201
    mapping_id = UUID(resp.json()["id"])

    current_tenant_id_var.set(tid)
    audit = await db_session.scalar(
        select(AuditLog).where(
            AuditLog.target_id == mapping_id,
            AuditLog.action == "domain_mapping.created",
        )
    )
    assert audit is not None
    assert audit.actor_role == "tenant_user"
    assert "impersonated_via_admin" not in audit.audit_metadata


# ----- critical negative: tenant_user CANNOT impersonate ---------------------


async def test_tenant_user_with_impersonation_header_is_rejected(client, db_session, make_jwt):
    """The CRITICAL negative test. A tenant_user sending the header is a
    privilege-escalation attempt — must hard-403, never silently scope
    to themselves, never escalate to another tenant. The detail string
    is greppable in production logs."""
    tid_self, _uid, token = await seed_tenant_user(db_session, make_jwt)
    # Even attempting to impersonate their OWN tenant is rejected — the
    # rule is "only admins may use this header", not "only admins may
    # use this header for a tenant they don't belong to".
    resp = await client.post(
        "/api/mappings",
        headers=_impersonate(token, tid_self),
        json=_MAPPING_BODY,
    )
    assert resp.status_code == 403, resp.text
    assert "only uponai_admin may impersonate" in resp.json()["detail"]


async def test_tenant_user_with_impersonation_header_targeting_other_tenant_rejected(
    client, db_session, make_jwt
):
    """Same rule, more pointed scenario: tenant_user attempts to reach
    a DIFFERENT tenant via the header. 403 before any scoping logic
    even sees the target id."""
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    other_tid = await seed_tenant(db_session, slug=f"other-{uuid4().hex[:6]}")
    await db_session.commit()

    resp = await client.post(
        "/api/mappings",
        headers=_impersonate(token, other_tid),
        json=_MAPPING_BODY,
    )
    assert resp.status_code == 403, resp.text
    assert "only uponai_admin may impersonate" in resp.json()["detail"]


# ----- target-tenant validation ---------------------------------------------


async def test_admin_with_malformed_uuid_header_400(client, db_session, make_jwt):
    _, admin_token = await seed_admin_user_with_jwt(db_session, make_jwt)
    resp = await client.post(
        "/api/mappings",
        headers={"Authorization": f"Bearer {admin_token}", "X-Acting-Tenant": "not-a-uuid"},
        json=_MAPPING_BODY,
    )
    assert resp.status_code == 400, resp.text
    assert "valid UUID" in resp.json()["detail"]


async def test_admin_with_nonexistent_tenant_404(client, db_session, make_jwt):
    _, admin_token = await seed_admin_user_with_jwt(db_session, make_jwt)
    resp = await client.post(
        "/api/mappings",
        headers=_impersonate(admin_token, uuid4()),
        json=_MAPPING_BODY,
    )
    assert resp.status_code == 404, resp.text
    assert "not found or not impersonatable" in resp.json()["detail"]


async def test_admin_with_soft_deleted_tenant_404(client, db_session, make_jwt):
    _, admin_token = await seed_admin_user_with_jwt(db_session, make_jwt)
    target_tid = await seed_tenant(db_session, slug=f"del-{uuid4().hex[:6]}")
    await db_session.commit()
    await _soft_delete_tenant(db_session, target_tid)

    resp = await client.post(
        "/api/mappings",
        headers=_impersonate(admin_token, target_tid),
        json=_MAPPING_BODY,
    )
    # Same shape as nonexistent — don't leak existence of soft-deleted rows.
    assert resp.status_code == 404, resp.text


async def test_admin_with_suspended_tenant_403(client, db_session, make_jwt):
    _, admin_token = await seed_admin_user_with_jwt(db_session, make_jwt)
    target_tid = await _seed_tenant_with_status(db_session, status="suspended")

    resp = await client.post(
        "/api/mappings",
        headers=_impersonate(admin_token, target_tid),
        json=_MAPPING_BODY,
    )
    assert resp.status_code == 403, resp.text
    assert "'suspended'" in resp.json()["detail"]


async def test_admin_with_archived_tenant_403(client, db_session, make_jwt):
    _, admin_token = await seed_admin_user_with_jwt(db_session, make_jwt)
    target_tid = await _seed_tenant_with_status(db_session, status="archived")

    resp = await client.post(
        "/api/mappings",
        headers=_impersonate(admin_token, target_tid),
        json=_MAPPING_BODY,
    )
    assert resp.status_code == 403, resp.text
    assert "'archived'" in resp.json()["detail"]


# ----- empty header treated as absent ---------------------------------------


async def test_admin_with_empty_header_value_treated_as_no_header(client, db_session, make_jwt):
    """Empty-string X-Acting-Tenant is treated as 'no impersonation' —
    so a frontend that clears its banner state by sending '' doesn't
    trigger a 400. The admin then falls through to the same 403 as a
    naked admin request on a tenant-scoped route."""
    _, admin_token = await seed_admin_user_with_jwt(db_session, make_jwt)
    resp = await client.post(
        "/api/mappings",
        headers={"Authorization": f"Bearer {admin_token}", "X-Acting-Tenant": ""},
        json=_MAPPING_BODY,
    )
    assert resp.status_code == 403  # tenant-route gate, NOT 400


# ----- admin-only routes are unaffected by impersonation status -------------


async def test_admin_ping_works_with_no_header(client, db_session, make_jwt):
    _, admin_token = await seed_admin_user_with_jwt(db_session, make_jwt)
    resp = await client.get("/api/admin/ping", headers=_auth(admin_token))
    assert resp.status_code == 200


async def test_admin_ping_still_works_while_impersonating(client, db_session, make_jwt):
    """Admin-only routes (require_role('uponai_admin')) accept admins
    regardless of impersonation state — the real user.role is unchanged."""
    _, admin_token = await seed_admin_user_with_jwt(db_session, make_jwt)
    target_tid = await seed_tenant(db_session, slug=f"ping-{uuid4().hex[:6]}")
    await db_session.commit()

    resp = await client.get(
        "/api/admin/ping",
        headers=_impersonate(admin_token, target_tid),
    )
    assert resp.status_code == 200


# ----- GET /api/admin/tenants ------------------------------------------------


async def test_admin_list_tenants_returns_active_only(client, db_session, make_jwt):
    """Selector endpoint returns only impersonatable tenants — UI never
    shows a row that would 403 on click."""
    _, admin_token = await seed_admin_user_with_jwt(db_session, make_jwt)
    active_a = await seed_tenant(db_session, slug=f"active-a-{uuid4().hex[:6]}")
    active_b = await seed_tenant(db_session, slug=f"active-b-{uuid4().hex[:6]}")
    suspended = await _seed_tenant_with_status(db_session, status="suspended")
    archived = await _seed_tenant_with_status(db_session, status="archived")
    deleted = await seed_tenant(db_session, slug=f"deleted-{uuid4().hex[:6]}")
    await db_session.commit()
    await _soft_delete_tenant(db_session, deleted)

    resp = await client.get("/api/admin/tenants", headers=_auth(admin_token))
    assert resp.status_code == 200, resp.text
    ids = {row["id"] for row in resp.json()}
    assert str(active_a) in ids
    assert str(active_b) in ids
    assert str(suspended) not in ids
    assert str(archived) not in ids
    assert str(deleted) not in ids


async def test_admin_list_tenants_rejected_for_tenant_user(client, db_session, make_jwt):
    _, _, token = await seed_tenant_user(db_session, make_jwt)
    resp = await client.get("/api/admin/tenants", headers=_auth(token))
    assert resp.status_code == 403


# ----- Phase 1.7.3: cross-tenant isolation under impersonation --------------
#
# The phase's load-bearing security claim: while an admin is impersonating
# tenant A, no API surface can reach tenant B's data. The do_orm_execute
# listener carries this for every TenantMixin SELECT, so the test approach
# is "seed two tenants, impersonate one, prove the other's rows are
# invisible at the API." If any of these fail it's a multi-tenant leak —
# regression-block ship.


async def _insert_credential_in_tenant(
    db_session,
    *,
    tenant_id: UUID,
    user_id: UUID,
    label: str = "Source",
) -> UUID:
    """Insert a minimal source credential row in a specific tenant. Junk
    encrypted blobs because the isolation tests don't read them."""
    cred_id = uuid4()
    await db_session.execute(
        text(
            """
            INSERT INTO platform_credentials
              (id, tenant_id, label, role, base_url, auth_method,
               encrypted_dek, encrypted_payload, iv, auth_tag,
               created_by_user_id)
            VALUES (:id, :tid, :label, 'source',
                    'https://portal.example.com/ns-api/v2',
                    'oauth2_password_grant',
                    :blob, :blob, :iv, :tag, :uid)
            """
        ),
        {
            "id": cred_id,
            "tid": tenant_id,
            "label": label,
            "blob": b"x" * 16,
            "iv": b"x" * 12,
            "tag": b"x" * 16,
            "uid": user_id,
        },
    )
    return cred_id


async def _insert_user_in_tenant(db_session, tenant_id: UUID) -> UUID:
    """Insert a tenant_user row to satisfy created_by_user_id FKs."""
    uid = uuid4()
    await db_session.execute(
        text(
            """
            INSERT INTO users (id, external_id, email, name, role, tenant_id)
            VALUES (:id, :ext, :email, 'Anon', 'tenant_user', :tid)
            """
        ),
        {
            "id": uid,
            "ext": f"auth0|{uuid4().hex}",
            "email": f"{uuid4().hex[:8]}@example.com",
            "tid": tenant_id,
        },
    )
    return uid


async def _seed_two_tenants_with_data(db_session) -> tuple[UUID, UUID, UUID, UUID, UUID, UUID]:
    """Two tenants, each with one user, one credential, one mapping.
    Returns (tid_a, cred_a, mapping_a, tid_b, cred_b, mapping_b).
    Commits at the end so route-test sessions see the rows."""
    tid_a = await seed_tenant(db_session, slug=f"iso-a-{uuid4().hex[:6]}")
    tid_b = await seed_tenant(db_session, slug=f"iso-b-{uuid4().hex[:6]}")
    uid_a = await _insert_user_in_tenant(db_session, tid_a)
    uid_b = await _insert_user_in_tenant(db_session, tid_b)
    cred_a = await _insert_credential_in_tenant(
        db_session, tenant_id=tid_a, user_id=uid_a, label="A source"
    )
    cred_b = await _insert_credential_in_tenant(
        db_session, tenant_id=tid_b, user_id=uid_b, label="B source"
    )
    mapping_a = uuid4()
    mapping_b = uuid4()
    await db_session.execute(
        text(
            """
            INSERT INTO domain_mappings
              (id, tenant_id, source_domain, destination_domain,
               same_domain_name, postscript_strategy,
               source_credential_id, created_by_user_id)
            VALUES (:id, :tid, :sd, :sd, true, 'keep', :scid, :uid)
            """
        ),
        {
            "id": mapping_a,
            "tid": tid_a,
            "sd": "a-only.example.com",
            "scid": cred_a,
            "uid": uid_a,
        },
    )
    await db_session.execute(
        text(
            """
            INSERT INTO domain_mappings
              (id, tenant_id, source_domain, destination_domain,
               same_domain_name, postscript_strategy,
               source_credential_id, created_by_user_id)
            VALUES (:id, :tid, :sd, :sd, true, 'keep', :scid, :uid)
            """
        ),
        {
            "id": mapping_b,
            "tid": tid_b,
            "sd": "b-only.example.com",
            "scid": cred_b,
            "uid": uid_b,
        },
    )
    await db_session.commit()
    return tid_a, cred_a, mapping_a, tid_b, cred_b, mapping_b


async def test_isolation_admin_impersonating_a_sees_only_a_mappings(client, db_session, make_jwt):
    """LOAD-BEARING. List endpoints must honor the impersonated scope.
    Admin → impersonate A → GET /api/mappings returns A's mapping only,
    never B's. A leak here is a multi-tenant data breach."""
    _, admin_token = await seed_admin_user_with_jwt(db_session, make_jwt)
    tid_a, _, mapping_a, _, _, mapping_b = await _seed_two_tenants_with_data(db_session)

    resp = await client.get("/api/mappings", headers=_impersonate(admin_token, tid_a))
    assert resp.status_code == 200, resp.text
    ids = {row["id"] for row in resp.json()}
    assert str(mapping_a) in ids
    assert str(mapping_b) not in ids, (
        f"LEAK: tenant B's mapping visible while impersonating A. ids={ids}"
    )


async def test_isolation_admin_impersonating_a_cannot_fetch_b_mapping_by_id(
    client, db_session, make_jwt
):
    """LOAD-BEARING. Direct-by-id lookup also honors scope — guessing a
    cross-tenant id must 404, never 200. The do_orm_execute listener
    injects the tenant_id WHERE clause on the SELECT, so the row is
    invisible to the impersonated session."""
    _, admin_token = await seed_admin_user_with_jwt(db_session, make_jwt)
    tid_a, _, _, _, _, mapping_b = await _seed_two_tenants_with_data(db_session)

    resp = await client.get(f"/api/mappings/{mapping_b}", headers=_impersonate(admin_token, tid_a))
    assert resp.status_code == 404, resp.text


async def test_isolation_admin_impersonating_a_sees_only_a_credentials(
    client, db_session, make_jwt
):
    """Same listener carries credentials. A → impersonate A → only A's
    credentials, never B's."""
    _, admin_token = await seed_admin_user_with_jwt(db_session, make_jwt)
    tid_a, cred_a, _, _, cred_b, _ = await _seed_two_tenants_with_data(db_session)

    resp = await client.get("/api/credentials", headers=_impersonate(admin_token, tid_a))
    assert resp.status_code == 200, resp.text
    labels = {row["label"] for row in resp.json()}
    assert "A source" in labels
    assert "B source" not in labels, (
        f"LEAK: tenant B's credential visible while impersonating A. labels={labels}"
    )
    ids = {row["id"] for row in resp.json()}
    assert str(cred_a) in ids
    assert str(cred_b) not in ids


async def test_isolation_source_domains_rejects_credential_id_from_other_tenant(
    client, db_session, make_jwt
):
    """GET /api/source-domains?credential_id=<B's id> while impersonating
    A must 404 (the credential lookup is tenant-scoped and rejects before
    any NetSapiens call — verified by NOT mocking the transport: if the
    scope check failed, this test would crash on the unmocked outbound)."""
    _, admin_token = await seed_admin_user_with_jwt(db_session, make_jwt)
    tid_a, _, _, _, cred_b, _ = await _seed_two_tenants_with_data(db_session)

    resp = await client.get(
        f"/api/source-domains?credential_id={cred_b}",
        headers=_impersonate(admin_token, tid_a),
    )
    assert resp.status_code == 404, resp.text
    assert "not found in this tenant" in resp.json()["detail"]


async def test_isolation_switching_impersonation_flips_the_view(client, db_session, make_jwt):
    """No cross-request cache leak: admin impersonates A, sees A; switches
    header to B, sees B. Each request resolves scope independently via
    get_current_user → current_tenant_id_var."""
    _, admin_token = await seed_admin_user_with_jwt(db_session, make_jwt)
    tid_a, _, mapping_a, tid_b, _, mapping_b = await _seed_two_tenants_with_data(db_session)

    resp_a = await client.get("/api/mappings", headers=_impersonate(admin_token, tid_a))
    a_ids = {row["id"] for row in resp_a.json()}
    assert str(mapping_a) in a_ids and str(mapping_b) not in a_ids

    resp_b = await client.get("/api/mappings", headers=_impersonate(admin_token, tid_b))
    b_ids = {row["id"] for row in resp_b.json()}
    assert str(mapping_b) in b_ids and str(mapping_a) not in b_ids
