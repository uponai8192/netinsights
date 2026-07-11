"""Tenant scoping context variables and helpers.

The auth middleware (Phase 1.2) populates `current_tenant_id_var` per request.
The do_orm_execute event hook in `app.db.events` reads it on every query and
injects a tenant_id filter via with_loader_criteria.

Phase 1.7 adds `impersonation_active_var` — a request-scoped boolean set to
True when an uponai_admin has opted into acting as a specific tenant (via
the X-Acting-Tenant header, see app.auth.dependencies). The audit helper
reads this var and auto-stamps `impersonated_via_admin: true` into the
audit_log metadata of every write made while impersonation is active.

Two separate vars (not one nullable) so the "is this impersonation?" check
is a cheap boolean read at the audit-write seam — independent of whether
current_tenant_id_var happens to be NULL or set for unrelated reasons.
"""

from __future__ import annotations

from contextvars import ContextVar, Token
from uuid import UUID

current_tenant_id_var: ContextVar[UUID | None] = ContextVar("current_tenant_id", default=None)
impersonation_active_var: ContextVar[bool] = ContextVar("impersonation_active", default=False)


class TenantContextMissingError(RuntimeError):
    """Raised in dev/test when a tenant-scoped query runs with no tenant context."""


def set_tenant(tenant_id: UUID | None) -> Token[UUID | None]:
    return current_tenant_id_var.set(tenant_id)


def reset_tenant(token: Token[UUID | None]) -> None:
    current_tenant_id_var.reset(token)
