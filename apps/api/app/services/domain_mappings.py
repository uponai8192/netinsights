"""Domain mappings service: list / get / create / update / delete.

Tenant-scoped via TenantMixin on the DomainMapping model — every SELECT
is auto-filtered by current_tenant_id_var (Phase 1.1 do_orm_execute
listener), so cross-tenant access naturally returns nothing.

Service-layer invariants surfaced as ValueError (route translates to 422):

1. `postscript_strategy='override'` requires non-null `destination_postscript`.
   Matches the DB CHECK constraint
   ck_domain_mappings_postscript_override_requires_destination. Service
   pre-checks so the user gets a clean 422 instead of an IntegrityError-
   shaped 500.

2. `same_domain_name=true` forces `destination_domain := source_domain`.
   This is a consistency rule enforced at every write. The frontend hides
   the destination_domain field when same_domain_name=true; the service
   enforces it server-side as defense for direct API access. Audit
   reflects the auto-correction in `changed_fields`.

3. Per-tenant uniqueness of `source_domain` among active (non-deleted)
   mappings. Matches the partial unique index
   ux_domain_mappings_tenant_source. Service pre-checks via SELECT before
   INSERT/UPDATE. Pre-check carries a theoretical race window with
   concurrent POSTs of the same source_domain; acceptable at current
   single-tenant low-volume usage. Phase 5+ should revisit if concurrent
   tenant-side editing ever becomes a real concern.

The partial-update logic and no-audit-on-noop semantics mirror Phase
1.4d's tenant_settings service.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.tenant_context import current_tenant_id_var
from app.models.domain_mapping import DomainMapping
from app.models.platform_credential import PlatformCredential
from app.services import audit


@dataclass(frozen=True)
class DomainMappingSnapshot:
    id: UUID
    source_domain: str
    destination_domain: str
    same_domain_name: bool
    postscript_strategy: str
    source_postscript: str | None
    destination_postscript: str | None
    notes: str | None
    destination_credential_id: UUID | None
    created_by_user_id: UUID
    created_at: datetime
    updated_at: datetime


_UPDATABLE_FIELDS: frozenset[str] = frozenset(
    {
        "source_domain",
        "destination_domain",
        "same_domain_name",
        "postscript_strategy",
        "source_postscript",
        "destination_postscript",
        "notes",
        "destination_credential_id",
    }
)

_NULLABLE_FIELDS: frozenset[str] = frozenset(
    {
        "source_postscript",
        "destination_postscript",
        "notes",
        # explicit null unlinks the destination credential.
        "destination_credential_id",
    }
)


def _snapshot(row: DomainMapping) -> DomainMappingSnapshot:
    return DomainMappingSnapshot(
        id=row.id,
        source_domain=row.source_domain,
        destination_domain=row.destination_domain,
        same_domain_name=row.same_domain_name,
        postscript_strategy=row.postscript_strategy,
        source_postscript=row.source_postscript,
        destination_postscript=row.destination_postscript,
        notes=row.notes,
        destination_credential_id=row.destination_credential_id,
        created_by_user_id=row.created_by_user_id,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _snapshot_to_audit_dict(snapshot: DomainMappingSnapshot) -> dict:
    """JSON-safe dict for the audit_log JSONB columns (UUIDs and datetimes
    are coerced to strings)."""
    d = asdict(snapshot)
    d["id"] = str(snapshot.id)
    d["created_by_user_id"] = str(snapshot.created_by_user_id)
    d["created_at"] = snapshot.created_at.isoformat()
    d["updated_at"] = snapshot.updated_at.isoformat()
    d["destination_credential_id"] = (
        str(snapshot.destination_credential_id)
        if snapshot.destination_credential_id is not None
        else None
    )
    return d


def _require_tenant_context() -> UUID:
    tid = current_tenant_id_var.get()
    if tid is None:
        raise RuntimeError("domain_mappings service called without tenant context")
    return tid


def _validate_invariants(
    *,
    postscript_strategy: str,
    destination_postscript: str | None,
) -> None:
    """Invariant 1: override-strategy requires destination_postscript."""
    if postscript_strategy == "override" and not destination_postscript:
        raise ValueError("destination_postscript is required when postscript_strategy='override'")


def compose_destination_domain(
    *,
    source_domain: str,
    source_postscript: str | None,
    destination_postscript: str | None,
    postscript_strategy: str,
) -> str:
    """Resolve the destination_domain a captured mapping should carry.

    The single source of truth for the source→destination transformation
    used in BOTH the capture path (``ensure_mapping_from_default``) and
    the one-time backfill script — they MUST not drift, so both call
    this helper. Pure function, no DB access.

    Rules:
      - ``strategy='keep'``: destination is identical to source.
      - ``strategy='override'`` with no source_postscript: append
        destination_postscript (works for abcref-style domains where
        source has no postscript to strip).
      - ``strategy='override'`` with source_postscript that matches:
        strip the source postscript and append the destination one
        (handles ``.mv → .myvoip``, ``.50tel → .50t``, etc).
      - ``strategy='override'`` with source_postscript that does NOT
        match: leave the source domain whole and append — same shape
        as the no-postscript case, so heterogeneous source lists work
        without breaking sub-domains the postscript doesn't apply to.
    """
    if postscript_strategy == "keep":
        return source_domain
    # override
    base = source_domain
    if source_postscript and source_domain.endswith(source_postscript):
        base = source_domain[: -len(source_postscript)]
    return base + (destination_postscript or "")


async def _check_unique_source(
    session: AsyncSession,
    source_domain: str,
    *,
    exclude_id: UUID | None = None,
) -> None:
    """Pre-check for the partial unique index ux_domain_mappings_tenant_source.

    Auto-tenant-scoped via the TenantMixin listener. If a different active
    row in the current tenant already has this source_domain, raise
    ValueError so the route can translate to 422.
    """
    stmt = select(DomainMapping.id).where(
        DomainMapping.source_domain == source_domain,
        DomainMapping.deleted_at.is_(None),
    )
    if exclude_id is not None:
        stmt = stmt.where(DomainMapping.id != exclude_id)
    existing = await session.scalar(stmt)
    if existing is not None:
        raise ValueError(
            f"A mapping for source domain {source_domain!r} already exists in this tenant"
        )


async def _load_mapping(session: AsyncSession, mapping_id: UUID) -> DomainMapping | None:
    """Tenant-scoped lookup, excluding soft-deleted rows."""
    return await session.scalar(
        select(DomainMapping).where(
            DomainMapping.id == mapping_id,
            DomainMapping.deleted_at.is_(None),
        )
    )


# ----- list / get -------------------------------------------------------------


async def list_mappings(session: AsyncSession) -> list[DomainMappingSnapshot]:
    """All non-deleted mappings for the current tenant, sorted by source_domain ASC."""
    _require_tenant_context()
    result = await session.scalars(
        select(DomainMapping)
        .where(DomainMapping.deleted_at.is_(None))
        .order_by(DomainMapping.source_domain.asc())
    )
    return [_snapshot(row) for row in result]


async def get_mapping(session: AsyncSession, mapping_id: UUID) -> DomainMappingSnapshot | None:
    """Single mapping by id, tenant-scoped, None for missing or soft-deleted."""
    _require_tenant_context()
    row = await _load_mapping(session, mapping_id)
    return _snapshot(row) if row is not None else None


# ----- create -----------------------------------------------------------------


async def create_mapping(
    session: AsyncSession,
    *,
    source_domain: str,
    destination_domain: str,
    same_domain_name: bool,
    postscript_strategy: str,
    source_postscript: str | None,
    destination_postscript: str | None,
    notes: str | None,
    created_by_user_id: UUID,
    actor_role: str | None,
    ip: str | None,
    user_agent: str | None,
) -> DomainMappingSnapshot:
    tenant_id = _require_tenant_context()

    # Invariant 2: same_domain_name=true forces destination=source.
    if same_domain_name:
        destination_domain = source_domain

    # Invariant 1: override-strategy requires destination_postscript.
    _validate_invariants(
        postscript_strategy=postscript_strategy,
        destination_postscript=destination_postscript,
    )

    # Invariant 3: per-tenant unique source_domain (active).
    await _check_unique_source(session, source_domain)

    row = DomainMapping(
        tenant_id=tenant_id,
        source_domain=source_domain,
        destination_domain=destination_domain,
        same_domain_name=same_domain_name,
        postscript_strategy=postscript_strategy,
        source_postscript=source_postscript,
        destination_postscript=destination_postscript,
        notes=notes,
        created_by_user_id=created_by_user_id,
    )
    session.add(row)
    await session.flush()
    snap = _snapshot(row)

    await audit.record(
        session,
        action="domain_mapping.created",
        actor_user_id=created_by_user_id,
        actor_role=actor_role,
        tenant_id=tenant_id,
        target_type="domain_mapping",
        target_id=row.id,
        before=None,
        after=_snapshot_to_audit_dict(snap),
        extra={},
        ip=ip,
        user_agent=user_agent,
    )

    return snap


# ----- update -----------------------------------------------------------------


async def update_mapping(
    session: AsyncSession,
    mapping_id: UUID,
    *,
    updates: dict,
    actor_user_id: UUID,
    actor_role: str | None,
    ip: str | None,
    user_agent: str | None,
) -> DomainMappingSnapshot | None:
    tenant_id = _require_tenant_context()

    unknown = set(updates) - _UPDATABLE_FIELDS
    if unknown:
        raise ValueError(f"unknown fields: {sorted(unknown)!r}")

    null_violators = sorted(
        k for k, v in updates.items() if v is None and k not in _NULLABLE_FIELDS
    )
    if null_violators:
        raise ValueError(f"cannot set non-nullable field(s) to null: {null_violators!r}")

    row = await _load_mapping(session, mapping_id)
    if row is None:
        return None
    before = _snapshot(row)

    # A destination_credential_id link must point at a live credential
    # in this tenant carrying the 'destination' role. ValueError → 422.
    dest_cred_id = updates.get("destination_credential_id")
    if dest_cred_id is not None:
        cred = await session.get(PlatformCredential, dest_cred_id)
        if cred is None or cred.deleted_at is not None:
            raise ValueError(f"Credential {dest_cred_id} not found or deleted")
        if cred.tenant_id != tenant_id:
            raise ValueError("Credential does not belong to this tenant")
        if cred.role != "destination":
            raise ValueError(f"Credential role must be 'destination', got {cred.role!r}")

    # Invariant 3 is checked BEFORE setattr: SQLAlchemy autoflush on the
    # uniqueness SELECT would otherwise push the pending UPDATE first, and
    # the partial-unique-index violation would surface as an IntegrityError
    # at flush time instead of a clean ValueError → 422.
    new_source = updates.get("source_domain", row.source_domain)
    if new_source != row.source_domain:
        await _check_unique_source(session, new_source, exclude_id=row.id)

    for key, value in updates.items():
        setattr(row, key, value)

    # Invariant 2: same_domain_name=true forces destination=source.
    if row.same_domain_name:
        row.destination_domain = row.source_domain

    # Invariant 1: override-strategy requires destination_postscript.
    _validate_invariants(
        postscript_strategy=row.postscript_strategy,
        destination_postscript=row.destination_postscript,
    )

    await session.flush()
    after = _snapshot(row)

    changed = sorted(k for k in _UPDATABLE_FIELDS if getattr(before, k) != getattr(after, k))

    if changed:
        await audit.record(
            session,
            action="domain_mapping.updated",
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            tenant_id=tenant_id,
            target_type="domain_mapping",
            target_id=row.id,
            before=_snapshot_to_audit_dict(before),
            after=_snapshot_to_audit_dict(after),
            extra={"changed_fields": changed},
            ip=ip,
            user_agent=user_agent,
        )

    return after


# ----- materialize from credential default (Phase 2-vi.2b) -------------------


async def ensure_mapping_from_default(
    session: AsyncSession,
    *,
    source_credential_id: UUID,
    source_domain: str,
    created_by_user_id: UUID,
    actor_role: str | None,
    ip: str | None,
    user_agent: str | None,
) -> tuple[DomainMappingSnapshot, bool]:
    """Resolve or create a domain_mappings row for the given source domain.

    Idempotent on (tenant_id, source_domain) — if an active row already
    exists, returns it unchanged (created=False). Otherwise, materializes
    a new row from the source credential's default mapping rule
    (created=True). The default rule must be configured (the credential's
    default_same_domain_name + default_postscript_strategy must both be
    set) — otherwise raises ValueError.

    This is the lazy-materialization escape hatch for bulk reseller
    migrations: rather than pre-creating 602 mapping rows, the operator
    sets ONE rule on the source credential and rows are created on
    first preflight for each individual source domain.
    """
    tenant_id = _require_tenant_context()

    # Idempotent fast-path: existing active row wins. The auto-tenant
    # filter on TenantMixin means we can't accidentally see another
    # tenant's row.
    existing = await session.scalar(
        select(DomainMapping).where(
            DomainMapping.source_domain == source_domain,
            DomainMapping.deleted_at.is_(None),
        )
    )
    if existing is not None:
        # Heal legacy rows: mappings created via the pre-2-i Configure
        # form predate the source_credential_id column being writable
        # from the UI, so they sit with source_credential_id=NULL and
        # preflight rejects them outright. The user clicking Capture
        # under a specific source credential IS the assertion of which
        # credential owns this domain — fill it in. Same logic for
        # destination_credential_id when both: legacy row missing it AND
        # the calling credential's default supplies one. Postscript
        # fields are NEVER touched — those were explicitly set by the
        # user when the legacy mapping was created.
        healed = False
        if existing.source_credential_id is None:
            existing.source_credential_id = source_credential_id
            healed = True
        if existing.destination_credential_id is None:
            src_cred_for_heal = await session.scalar(
                select(PlatformCredential).where(
                    PlatformCredential.id == source_credential_id,
                    PlatformCredential.deleted_at.is_(None),
                )
            )
            if (
                src_cred_for_heal is not None
                and src_cred_for_heal.default_destination_credential_id is not None
            ):
                existing.destination_credential_id = (
                    src_cred_for_heal.default_destination_credential_id
                )
                healed = True
        if healed:
            await session.flush()
            snap = _snapshot(existing)
            await audit.record(
                session,
                action="domain_mapping.healed_from_default",
                actor_user_id=created_by_user_id,
                actor_role=actor_role,
                tenant_id=tenant_id,
                target_type="domain_mapping",
                target_id=existing.id,
                before=None,
                after=_snapshot_to_audit_dict(snap),
                extra={"source_credential_id": str(source_credential_id)},
                ip=ip,
                user_agent=user_agent,
            )
            return snap, False
        return _snapshot(existing), False

    # Load the source credential to read its default-mapping fields. The
    # credential is tenant-scoped because the do_orm_execute listener
    # injects the WHERE clause, so a cross-tenant credential_id misses.
    src_cred = await session.scalar(
        select(PlatformCredential).where(
            PlatformCredential.id == source_credential_id,
            PlatformCredential.deleted_at.is_(None),
        )
    )
    if src_cred is None:
        raise ValueError(f"Source credential {source_credential_id} not found in this tenant")
    if src_cred.role != "source":
        raise ValueError(
            f"Credential {source_credential_id} has role {src_cred.role!r}, "
            "default mapping only applies to source credentials"
        )

    same = src_cred.default_same_domain_name
    strategy = src_cred.default_postscript_strategy
    dest_postscript = src_cred.default_destination_postscript
    src_postscript = src_cred.default_source_postscript
    dest_cred_id = src_cred.default_destination_credential_id

    if same is not True or strategy is None:
        raise ValueError(
            f"Source credential {source_credential_id} has no default mapping rule "
            "configured. Set one via PUT /api/credentials/{id}/default-mapping, "
            "or create an explicit per-domain mapping."
        )

    # Apply the default rule + the per-domain source_domain. We compose
    # the resolved destination_domain via the shared helper (one source
    # of truth for capture + backfill) so the captured mapping is
    # immediately migratable without a hand-edit. The mapping row's
    # same_domain_name is then derived: True only when the composed
    # destination equals source exactly (i.e. ``keep`` or ``override``
    # with no postscript change for this source).
    _validate_invariants(
        postscript_strategy=strategy,
        destination_postscript=dest_postscript,
    )
    destination_domain = compose_destination_domain(
        source_domain=source_domain,
        source_postscript=src_postscript,
        destination_postscript=dest_postscript,
        postscript_strategy=strategy,
    )
    same_domain_name_resolved = destination_domain == source_domain

    row = DomainMapping(
        tenant_id=tenant_id,
        source_domain=source_domain,
        destination_domain=destination_domain,
        same_domain_name=same_domain_name_resolved,
        postscript_strategy=strategy,
        source_postscript=src_postscript,
        destination_postscript=dest_postscript,
        notes=None,
        source_credential_id=source_credential_id,
        destination_credential_id=dest_cred_id,
        created_by_user_id=created_by_user_id,
    )
    session.add(row)
    await session.flush()
    snap = _snapshot(row)

    await audit.record(
        session,
        action="domain_mapping.materialized_from_default",
        actor_user_id=created_by_user_id,
        actor_role=actor_role,
        tenant_id=tenant_id,
        target_type="domain_mapping",
        target_id=row.id,
        before=None,
        after=_snapshot_to_audit_dict(snap),
        extra={"source_credential_id": str(source_credential_id)},
        ip=ip,
        user_agent=user_agent,
    )

    return snap, True


# ----- delete -----------------------------------------------------------------


async def delete_mapping(
    session: AsyncSession,
    mapping_id: UUID,
    *,
    deleted_by_user_id: UUID,
    actor_role: str | None,
    ip: str | None,
    user_agent: str | None,
) -> bool:
    tenant_id = _require_tenant_context()
    row = await _load_mapping(session, mapping_id)
    if row is None:
        return False

    before = _snapshot(row)
    deleted_at = datetime.now(tz=before.created_at.tzinfo)
    row.deleted_at = deleted_at
    await session.flush()

    await audit.record(
        session,
        action="domain_mapping.deleted",
        actor_user_id=deleted_by_user_id,
        actor_role=actor_role,
        tenant_id=tenant_id,
        target_type="domain_mapping",
        target_id=row.id,
        before=_snapshot_to_audit_dict(before),
        after={"deleted_at": deleted_at.isoformat()},
        extra={},
        ip=ip,
        user_agent=user_agent,
    )

    return True
