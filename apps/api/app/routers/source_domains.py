"""Source-domain discovery — list every domain visible to a credential.

GET /api/source-domains?credential_id=<uuid>

Thin wrapper over ``NetSapiensClient.list_domains()``. Returns a compact
list view (domain, reseller, description, domain_type) so the operator
can pick which source domain to migrate.

The credential's own scope IS the visibility filter: a reseller-scoped
credential (e.g., ``202@AxtelConsulting``) enumerates every child
domain it can see; a domain-scoped credential returns a single-item
list. We do not pass a ``?reseller=`` filter — there isn't a portable
way to do that across platforms, and the credential already knows.

The credential is loaded through the tenant-scoped session, so only
the caller's own tenant's credentials are reachable. Credential role
is NOT enforced (a destination credential CAN be enumerated too —
useful for sanity-checking what's reachable on the dest platform).
The router name reflects the primary use case, not a hard
restriction.
"""

from __future__ import annotations

import logging
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import require_role
from app.cache import get_redis
from app.db.session import get_session
from app.engine.netsapiens.client import NetSapiensClient
from app.engine.netsapiens.errors import (
    NetSapiensAuthError,
    NetSapiensError,
    NetSapiensInvalidResponse,
)
from app.models.domain_mapping import DomainMapping
from app.models.preflight_run import PreflightRun
from app.models.user import User
from app.services.credentials import get_credential
from app.services.domain_mappings import ensure_mapping_from_default

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/source-domains", tags=["source-domains"])


class SourceDomainSchema(BaseModel):
    """Compact list view of one platform domain.

    Mirrors the ``Domain`` Pydantic model's identity-tier fields. We
    intentionally drop the ~40-field full record here: the UI only
    needs enough to render a picker row, and shipping the whole blob
    bloats the response (a reseller with 100+ domains x 40 fields
    each = a ~megabyte payload). The full record is one extra GET away
    if a caller needs it.
    """

    domain: str
    reseller: str | None = None
    description: str | None = None
    domain_type: str | None = None
    # 2026-06-24: capture-status overlay. None when no preflight has
    # ever run for the source-domain + credential combo; otherwise the
    # most recent preflight_run's status ("pending" / "running" /
    # "completed" / "failed") + its completed_at timestamp (null while
    # in-flight). Lets the UI render a "Captured" badge + sort so
    # operators don't have to remember which of 100+ domains they've
    # already processed.
    latest_preflight_status: str | None = None
    latest_preflight_completed_at: datetime | None = None


@router.get("", response_model=list[SourceDomainSchema])
async def list_source_domains(
    credential_id: UUID = Query(
        ...,
        description="ID of the platform credential whose visible domains to enumerate.",
    ),
    _user: User = Depends(require_role("tenant_user")),
    session: AsyncSession = Depends(get_session),
) -> list[SourceDomainSchema]:
    """List every domain reachable through the supplied credential.

    Errors normalized at the client boundary:
      - 404 if the credential does not exist in the caller's tenant.
      - 400 if the credential exists but is unsupported (e.g. an
        auth_method the v2 client does not implement yet).
      - 502 if the source platform itself rejects auth, returns a
        non-JSON response (parked-domain discipline), or otherwise
        fails the call.
    """
    redis = get_redis()
    credential = await get_credential(session, credential_id)
    if credential is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            f"Credential {credential_id} not found in this tenant",
        )

    try:
        client = await NetSapiensClient.from_credential(credential_id, session, redis)
    except NetSapiensError as exc:
        # Credential exists (we checked above), so any error here is
        # configuration — unsupported auth_method, etc.
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            str(exc),
        ) from exc

    try:
        domains = await client.list_domains()
    except NetSapiensAuthError as exc:
        log.warning(
            "source-domains.auth_failed credential_id=%s message=%s",
            credential_id,
            exc,
        )
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            f"Source platform rejected the credential: {exc}",
        ) from exc
    except NetSapiensInvalidResponse as exc:
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            f"Source platform returned an unexpected response: {exc}",
        ) from exc
    except NetSapiensError as exc:
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            f"Source platform call failed: {exc}",
        ) from exc

    # 2026-06-24: overlay capture status per domain. One query joins
    # domain_mappings (filtered to this source_credential_id) to its
    # most-recent preflight_run via a per-mapping subquery, then we
    # bucket the results by source_domain. Operator-visible as a
    # "Captured" badge + sort/filter on the SourceDomainsPage so they
    # don't have to memorize which of 100+ domains they've processed.
    #
    # Tenant scoping: the session loader injects tenant_id filtering
    # on DomainMapping / PreflightRun automatically — no need to add
    # it explicitly here.
    # Per-mapping correlated subqueries for the latest run's status +
    # completed_at — split into two because scalar_subquery returns
    # only one column. PostgreSQL plans this as two index lookups per
    # mapping row; for typical N=100 mappings that's fine.
    rows = await session.execute(
        select(
            DomainMapping.source_domain,
            select(PreflightRun.status)
            .where(PreflightRun.mapping_id == DomainMapping.id)
            .order_by(PreflightRun.created_at.desc())
            .limit(1)
            .correlate(DomainMapping)
            .scalar_subquery()
            .label("latest_status"),
            select(PreflightRun.completed_at)
            .where(PreflightRun.mapping_id == DomainMapping.id)
            .order_by(PreflightRun.created_at.desc())
            .limit(1)
            .correlate(DomainMapping)
            .scalar_subquery()
            .label("latest_completed_at"),
        )
        .where(DomainMapping.source_credential_id == credential_id)
        .where(DomainMapping.deleted_at.is_(None))
    )
    status_by_domain: dict[str, tuple[str | None, datetime | None]] = {
        src: (status, completed_at) for src, status, completed_at in rows
    }

    out: list[SourceDomainSchema] = []
    for d in domains:
        status_tuple = status_by_domain.get(d.domain, (None, None))
        out.append(
            SourceDomainSchema(
                domain=d.domain,
                reseller=d.reseller,
                description=d.description,
                domain_type=d.domain_type,
                latest_preflight_status=status_tuple[0],
                latest_preflight_completed_at=status_tuple[1],
            )
        )
    return out


class CaptureMappingRequest(BaseModel):
    """Request body for POST /api/source-domains/capture-mapping.

    credential_id identifies the source credential whose default mapping
    rule should be applied. source_domain is one of the domains returned
    by GET /api/source-domains for that credential.
    """

    credential_id: UUID
    source_domain: str = Field(min_length=1, max_length=253)


class CaptureMappingResponse(BaseModel):
    """Returned by capture-mapping. mapping_id is the resolved (existing or
    just-created) domain_mappings row; created indicates whether the row
    was synthesized this call (True) or already existed (False).

    The client uses mapping_id to start a preflight run. created is
    surfaced mostly for diagnostic / audit clarity in the UI banner.
    """

    mapping_id: UUID
    source_domain: str
    destination_domain: str
    same_domain_name: bool
    postscript_strategy: str
    destination_postscript: str | None
    destination_credential_id: UUID | None
    created: bool


@router.post(
    "/capture-mapping",
    response_model=CaptureMappingResponse,
    status_code=status.HTTP_200_OK,
)
async def capture_mapping(
    body: CaptureMappingRequest,
    request: Request,
    user: User = Depends(require_role("tenant_user")),
    session: AsyncSession = Depends(get_session),
) -> CaptureMappingResponse:
    """Resolve or materialize a domain_mappings row for a discovered
    source domain, using the source credential's default mapping rule.

    Idempotent: calling twice for the same (tenant, source_domain) pair
    returns the same mapping_id, created=False on the second call. This
    is the path SourceDomainsPage's Capture button takes before kicking
    off a preflight run — it lets the operator skip per-domain mapping
    setup when all 600+ reseller domains follow the same rule.
    """
    try:
        snap, created = await ensure_mapping_from_default(
            session,
            source_credential_id=body.credential_id,
            source_domain=body.source_domain,
            created_by_user_id=user.id,
            actor_role=user.role,
            ip=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent"),
        )
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    await session.commit()
    return CaptureMappingResponse(
        mapping_id=snap.id,
        source_domain=snap.source_domain,
        destination_domain=snap.destination_domain,
        same_domain_name=snap.same_domain_name,
        postscript_strategy=snap.postscript_strategy,
        destination_postscript=snap.destination_postscript,
        destination_credential_id=snap.destination_credential_id,
        created=created,
    )
