"""Admin-only endpoints (uponai_admin role gate).

Currently:
- /ping              — role-enforcement smoke test.
- /tenants           — list of impersonatable tenants for the Phase 1.7
                       impersonation selector. Only returns tenants the
                       admin could actually impersonate (active +
                       non-deleted), so the UI never offers a row that
                       would 404/403 on selection.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import require_role
from app.db.session import get_session
from app.models.tenant import Tenant

router = APIRouter(prefix="/api/admin", tags=["admin"])


class AdminPingResponse(BaseModel):
    role: str
    ok: bool


@router.get(
    "/ping",
    response_model=AdminPingResponse,
    dependencies=[Depends(require_role("uponai_admin"))],
)
async def admin_ping() -> AdminPingResponse:
    return AdminPingResponse(role="uponai_admin", ok=True)


class AdminTenantRow(BaseModel):
    id: UUID
    name: str
    slug: str
    status: str
    created_at: datetime


@router.get(
    "/tenants",
    response_model=list[AdminTenantRow],
    dependencies=[Depends(require_role("uponai_admin"))],
)
async def list_tenants(
    session: AsyncSession = Depends(get_session),
) -> list[AdminTenantRow]:
    """List active, non-deleted tenants for the impersonation selector.

    Tenants is NOT a TenantMixin table, so the do_orm_execute listener
    doesn't auto-scope; the query is naturally cross-tenant. Sorted by
    name for stable selector ordering. Suspended/archived tenants are
    excluded — they aren't impersonatable per
    _resolve_impersonation_target's invariants, so showing them would
    just give the operator a row that 403s on click.
    """
    rows = await session.scalars(
        select(Tenant)
        .where(Tenant.deleted_at.is_(None), Tenant.status == "active")
        .order_by(Tenant.name.asc())
    )
    return [
        AdminTenantRow(
            id=t.id,
            name=t.name,
            slug=t.slug,
            status=t.status,
            created_at=t.created_at,
        )
        for t in rows
    ]
