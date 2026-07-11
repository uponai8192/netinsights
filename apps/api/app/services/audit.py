"""Audit log helper.

One small async helper that constructs and ``session.add()``s an AuditLog row.
The caller is responsible for committing — the helper does not flush or
commit, so multiple records can be batched inside a single transaction.

Insert-only by design: ``audit_log`` is immutable (a Postgres trigger blocks
UPDATE/DELETE — see migration ``005_audit_log``). Because the ``do_orm_execute``
listener in :mod:`app.db.events` only filters SELECTs, audit inserts pass
through cleanly even when ``current_tenant_id_var`` is unset (e.g. during the
public signup flow).

The parameter is called ``extra`` (not ``metadata``) so the helper signature
never collides with SQLAlchemy's reserved ``Base.metadata`` attribute, in case
this function is ever lifted into a model module.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.tenant_context import impersonation_active_var
from app.models.audit_log import AuditLog


async def record(
    session: AsyncSession,
    *,
    action: str,
    actor_user_id: UUID | None,
    actor_role: str | None,
    tenant_id: UUID | None,
    target_type: str | None,
    target_id: UUID | None,
    before: dict | None = None,
    after: dict | None = None,
    extra: dict | None = None,
    ip: str | None = None,
    user_agent: str | None = None,
) -> None:
    # Phase 1.7 — auto-stamp impersonation marker. Auto-injection at the
    # write seam (not at call sites) guarantees the marker is present on
    # *every* write made while the impersonation context is active, with
    # no chance of a caller forgetting it. The structural marker
    # (actor_role='uponai_admin' + tenant_id IS NOT NULL) is the real
    # integrity guarantee; this metadata key is explicit reinforcement
    # so audit consumers can filter via JSONB containment without
    # joining users.
    metadata = dict(extra) if extra is not None else {}
    if impersonation_active_var.get():
        metadata["impersonated_via_admin"] = True

    row = AuditLog(
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        action=action,
        target_type=target_type,
        target_id=target_id,
        before_value=before,
        after_value=after,
        audit_metadata=metadata,
        ip_address=ip,
        user_agent=user_agent,
    )
    session.add(row)
