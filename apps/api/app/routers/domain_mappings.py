"""Domain mappings endpoints.

GET    /api/mappings            — list current tenant's active mappings
POST   /api/mappings            — create a new mapping
GET    /api/mappings/{id}       — fetch one
PATCH  /api/mappings/{id}       — partial update (1.4d pattern)
DELETE /api/mappings/{id}       — soft-delete

All routes gated to `tenant_user`. Service-layer ValueError translates to
422. Missing rows / cross-tenant access (None from service) translate to
404.

See PROJECT_ROADMAP.md Phase 1.5 for scope; DATA_MODEL.md § 2.5 for the
table; NETSAPIENS_API_SPEC.md § 2.3 for the per-tenant domain renaming
semantics this CRUD configures.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import require_role
from app.db.session import get_session
from app.models.user import User
from app.services import domain_mappings as domain_mappings_service

router = APIRouter(prefix="/api/mappings", tags=["domain-mappings"])


# ----- pydantic models --------------------------------------------------------


class DomainMappingCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_domain: str = Field(min_length=1, max_length=512)
    destination_domain: str = Field(min_length=1, max_length=512)
    same_domain_name: bool
    postscript_strategy: Literal["keep", "override"]
    source_postscript: str | None = Field(default=None, max_length=120)
    destination_postscript: str | None = Field(default=None, max_length=120)
    notes: str | None = Field(default=None, max_length=2000)


class DomainMappingUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_domain: str | None = Field(default=None, min_length=1, max_length=512)
    destination_domain: str | None = Field(default=None, min_length=1, max_length=512)
    same_domain_name: bool | None = None
    postscript_strategy: Literal["keep", "override"] | None = None
    source_postscript: str | None = Field(default=None, max_length=120)
    destination_postscript: str | None = Field(default=None, max_length=120)
    notes: str | None = Field(default=None, max_length=2000)
    destination_credential_id: UUID | None = None


class DomainMappingResponse(BaseModel):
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
    # Most recent completed migration's completion timestamp for this
    # mapping (None when never migrated successfully). Surfaces on the
    # Mappings page row so the operator can see at-a-glance which
    # customers have been migrated and when.
    last_migrated_at: datetime | None = None


# ----- helpers ----------------------------------------------------------------


def _to_response(snap, last_migrated_at: datetime | None = None) -> DomainMappingResponse:  # type: ignore[no-untyped-def]
    return DomainMappingResponse(
        id=snap.id,
        source_domain=snap.source_domain,
        destination_domain=snap.destination_domain,
        same_domain_name=snap.same_domain_name,
        postscript_strategy=snap.postscript_strategy,
        source_postscript=snap.source_postscript,
        destination_postscript=snap.destination_postscript,
        notes=snap.notes,
        destination_credential_id=snap.destination_credential_id,
        created_by_user_id=snap.created_by_user_id,
        created_at=snap.created_at,
        updated_at=snap.updated_at,
        last_migrated_at=last_migrated_at,
    )


def _client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def _user_agent(request: Request) -> str | None:
    return request.headers.get("user-agent")


# ----- routes -----------------------------------------------------------------


@router.get("", response_model=list[DomainMappingResponse])
async def list_mappings_endpoint(
    _user: User = Depends(require_role("tenant_user")),
    session: AsyncSession = Depends(get_session),
) -> list[DomainMappingResponse]:
    snapshots = await domain_mappings_service.list_mappings(session)

    # Bulk-load the most recent completed migration timestamp per mapping
    # (one query instead of N) so the Mappings page can render a
    # "Migrated on …" badge inline without an N+1 lookup per row. Only
    # ``status='completed'`` counts — failed / pending runs don't mean
    # the customer has been migrated.
    from sqlalchemy import func, select  # local: keep router-import surface tight

    from app.models.migration_run import MigrationRun

    last_migrated_by_mapping: dict[UUID, datetime] = {}
    if snapshots:
        mapping_ids = [s.id for s in snapshots]
        stmt = (
            select(
                MigrationRun.mapping_id,
                func.max(MigrationRun.completed_at).label("last_completed_at"),
            )
            .where(
                MigrationRun.mapping_id.in_(mapping_ids),
                MigrationRun.status == "completed",
            )
            .group_by(MigrationRun.mapping_id)
        )
        for row in (await session.execute(stmt)).all():
            last_migrated_by_mapping[row.mapping_id] = row.last_completed_at

    return [_to_response(s, last_migrated_by_mapping.get(s.id)) for s in snapshots]


@router.post(
    "",
    response_model=DomainMappingResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_mapping_endpoint(
    body: DomainMappingCreate,
    request: Request,
    user: User = Depends(require_role("tenant_user")),
    session: AsyncSession = Depends(get_session),
) -> DomainMappingResponse:
    try:
        snap = await domain_mappings_service.create_mapping(
            session,
            source_domain=body.source_domain,
            destination_domain=body.destination_domain,
            same_domain_name=body.same_domain_name,
            postscript_strategy=body.postscript_strategy,
            source_postscript=body.source_postscript,
            destination_postscript=body.destination_postscript,
            notes=body.notes,
            created_by_user_id=user.id,
            actor_role=user.role,
            ip=_client_ip(request),
            user_agent=_user_agent(request),
        )
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    await session.commit()
    return _to_response(snap)


@router.get("/{mapping_id}", response_model=DomainMappingResponse)
async def get_mapping_endpoint(
    mapping_id: UUID,
    _user: User = Depends(require_role("tenant_user")),
    session: AsyncSession = Depends(get_session),
) -> DomainMappingResponse:
    snap = await domain_mappings_service.get_mapping(session, mapping_id)
    if snap is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "mapping not found")
    return _to_response(snap)


@router.patch("/{mapping_id}", response_model=DomainMappingResponse)
async def patch_mapping_endpoint(
    mapping_id: UUID,
    body: DomainMappingUpdate,
    request: Request,
    user: User = Depends(require_role("tenant_user")),
    session: AsyncSession = Depends(get_session),
) -> DomainMappingResponse:
    updates = body.model_dump(exclude_unset=True)
    try:
        snap = await domain_mappings_service.update_mapping(
            session,
            mapping_id,
            updates=updates,
            actor_user_id=user.id,
            actor_role=user.role,
            ip=_client_ip(request),
            user_agent=_user_agent(request),
        )
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    if snap is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "mapping not found")
    await session.commit()
    return _to_response(snap)


@router.delete("/{mapping_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_mapping_endpoint(
    mapping_id: UUID,
    request: Request,
    user: User = Depends(require_role("tenant_user")),
    session: AsyncSession = Depends(get_session),
) -> None:
    ok = await domain_mappings_service.delete_mapping(
        session,
        mapping_id,
        deleted_by_user_id=user.id,
        actor_role=user.role,
        ip=_client_ip(request),
        user_agent=_user_agent(request),
    )
    if not ok:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "mapping not found")
    await session.commit()
