"""Migration endpoints — start a migration run and read back results.

POST /api/migration-runs              — start a new migration for a preflight
GET  /api/migration-runs/{id}         — fetch one run with status + report
GET  /api/migration-runs?mapping_id=… — list runs (optional mapping filter)

Mirrors ``app/routers/preflight.py`` shape: the POST pre-creates the
pending row + commits, then enqueues ``start_migration_task`` via
Celery. The run's status transitions (pending → running →
completed/failed) become visible to the GET poll loop as the worker
progresses.

Tenant scoping comes from the auth dependency setting
``current_tenant_id_var``; the service layer's
``do_orm_execute`` listener auto-filters by tenant.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import require_role
from app.cache import get_redis
from app.celery_app import celery_app
from app.db.session import get_session
from app.db.tenant_context import current_tenant_id_var
from app.engine.netsapiens.client import NetSapiensClient
from app.models.domain_mapping import DomainMapping
from app.models.migration_run import MigrationRun
from app.models.user import User
from app.services.migration import (
    MigrationAlreadyInProgress,
    MigrationMappingMisconfigured,
    MigrationPreflightNotComplete,
    MigrationPreflightNotFound,
    create_pending_migration_run,
)
from app.services.migration.validate import validate_run
from app.tasks.migration import start_migration_task

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/migration-runs", tags=["migrations"])


# ----- request / response schemas --------------------------------------------


class StartMigrationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preflight_run_id: UUID
    dry_run: bool = False


class MigrationRunAccepted(BaseModel):
    """202 response from POST — operator polls GET /{run_id} for state."""

    run_id: UUID
    status: str = "pending"


class MigrationRunSummary(BaseModel):
    """List-view row — no report blob (kept light for the list page)."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    mapping_id: UUID
    preflight_run_id: UUID
    status: str
    started_at: datetime | None
    completed_at: datetime | None
    error_message: str | None
    created_at: datetime
    updated_at: datetime


class MigrationRunDetail(BaseModel):
    """Detail-view row — includes the full report JSONB.

    ``report`` is the D8 validation report (source_domain,
    destination_domain, duration_seconds, entity_counts dict,
    warnings list, errors list). May be ``None`` while the run is
    still ``pending`` or ``running`` — the orchestrator writes it
    at terminal status only.
    """

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    mapping_id: UUID
    preflight_run_id: UUID
    status: str
    started_at: datetime | None
    completed_at: datetime | None
    error_message: str | None
    celery_task_id: str | None = None
    report: dict[str, Any] | None
    validation_report: dict[str, Any] | None = None
    created_at: datetime
    updated_at: datetime


# ----- routes ----------------------------------------------------------------


@router.post(
    "",
    response_model=MigrationRunAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def start_migration_endpoint(
    body: StartMigrationRequest,
    _user: User = Depends(require_role("tenant_user")),
    session: AsyncSession = Depends(get_session),
) -> MigrationRunAccepted:
    """Enqueue a migration for a preflight run.

    Creates a *pending* MigrationRun row, commits it, then enqueues
    ``start_migration_task`` via Celery. The run's status transitions
    (pending → running → completed/failed) are visible via the GET
    endpoint once the worker picks up the task.

    Errors map to HTTP status:
      - 404 if preflight_run_id doesn't exist in this tenant.
      - 400 if preflight_run isn't in ``completed`` status.
      - 400 if the mapping has no destination credential.
      - 409 if another migration for the same mapping is in flight.
    """
    try:
        run = await create_pending_migration_run(
            session,
            preflight_run_id=body.preflight_run_id,
            dry_run=body.dry_run,
        )
    except MigrationPreflightNotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except MigrationPreflightNotComplete as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    except MigrationMappingMisconfigured as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    except MigrationAlreadyInProgress as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc

    await session.commit()
    tenant_id = current_tenant_id_var.get()
    try:
        start_migration_task.delay(str(run.id), str(tenant_id), body.dry_run)
    except Exception:
        # Broker unavailable or (in eager-mode tests) task raised —
        # either way the run row is persisted; the worker / retry
        # mechanism will pick it up. Never surface task-execution
        # errors as HTTP 5xx from the enqueue endpoint.
        log.exception("migration task enqueue error run_id=%s", run.id)
    return MigrationRunAccepted(run_id=run.id, status=run.status)


@router.get("", response_model=list[MigrationRunSummary])
async def list_migrations_endpoint(
    mapping_id: UUID | None = None,
    _user: User = Depends(require_role("tenant_user")),
    session: AsyncSession = Depends(get_session),
) -> list[MigrationRunSummary]:
    """List migration runs visible to this tenant.

    Optional ``mapping_id`` query param scopes to a single mapping
    (e.g., for the per-mapping migration history page). Most recent
    first."""
    stmt = select(MigrationRun).order_by(MigrationRun.created_at.desc())
    if mapping_id is not None:
        stmt = stmt.where(MigrationRun.mapping_id == mapping_id)
    rows = (await session.scalars(stmt)).all()
    return [MigrationRunSummary.model_validate(r) for r in rows]


@router.get("/{run_id}", response_model=MigrationRunDetail)
async def get_migration_endpoint(
    run_id: UUID,
    _user: User = Depends(require_role("tenant_user")),
    session: AsyncSession = Depends(get_session),
) -> MigrationRunDetail:
    """Fetch one migration run with its full report.

    Used by the operator's poll loop. ``report`` is ``None`` while
    the run is pending or running — clients should also key off
    ``status`` to decide what to render."""
    run = await session.get(MigrationRun, run_id)
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Migration run not found")
    # Defense-in-depth: verify the run's mapping is visible to this
    # tenant (the do_orm_execute filter already enforces this on the
    # session.get above, but the explicit check makes the contract
    # obvious to readers).
    mapping = await session.scalar(select(DomainMapping).where(DomainMapping.id == run.mapping_id))
    if mapping is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Migration run not found")
    return MigrationRunDetail.model_validate(run)


@router.post("/{run_id}/kill", response_model=MigrationRunDetail)
async def kill_migration_endpoint(
    run_id: UUID,
    _user: User = Depends(require_role("tenant_user")),
    session: AsyncSession = Depends(get_session),
) -> MigrationRunDetail:
    """Operator-initiated kill of a pending or running migration.

    Surgically revokes the Celery task via its persisted
    ``celery_task_id`` (worker-side set-point written at the
    pending → running transition) so other in-flight migrations on
    the same worker pool keep running. Then marks the row failed so
    the mapping is unlocked and re-triggerable.

    Errors:
      - 404 if the run does not exist in this tenant.
      - 409 if the run is already in a terminal state (completed/failed).
    """
    run = await session.get(MigrationRun, run_id)
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Migration run not found")
    mapping = await session.scalar(select(DomainMapping).where(DomainMapping.id == run.mapping_id))
    if mapping is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Migration run not found")
    if run.status not in ("pending", "running"):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"Migration run already terminal (status={run.status!r})",
        )

    # Revoke the Celery task first so it can't commit "completed" over
    # our "failed" between the UPDATE below and the worker noticing.
    # terminate=True sends SIGTERM (default) to kill the worker child
    # mid-task — the task's own session never gets to commit.
    if run.celery_task_id:
        try:
            celery_app.control.revoke(run.celery_task_id, terminate=True)
        except Exception:
            # Broker hiccup — log + continue with the DB update. The
            # row's "failed" state is what unblocks the operator, even
            # if the task itself somehow keeps running (it will then
            # fail to commit because the row's already terminal).
            log.exception("kill: celery revoke failed run_id=%s", run_id)

    run.status = "failed"
    run.error_message = "Killed by operator"
    run.completed_at = datetime.now(UTC)
    await session.commit()
    return MigrationRunDetail.model_validate(run)


@router.post("/{run_id}/validate", response_model=MigrationRunDetail)
async def revalidate_migration_endpoint(
    run_id: UUID,
    _user: User = Depends(require_role("tenant_user")),
    session: AsyncSession = Depends(get_session),
) -> MigrationRunDetail:
    """Re-run the post-WRITE_ORDER existence check on a completed run.

    Same validator the orchestrator runs at completion; lets the operator
    re-check after Atlantech's eventual-consistency catches up (or after
    a manual fix on destination). Overwrites ``validation_report``.

    Only runs on terminal status (completed/failed). A pending/running
    migration's writes aren't done yet — validation would race.
    """
    run = await session.get(MigrationRun, run_id)
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Migration run not found")
    mapping = await session.scalar(select(DomainMapping).where(DomainMapping.id == run.mapping_id))
    if mapping is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Migration run not found")
    if run.status not in ("completed", "failed"):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"Re-validate only allowed on terminal runs (status={run.status!r})",
        )
    if mapping.destination_credential_id is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Mapping has no destination credential — cannot validate",
        )

    redis = get_redis()
    try:
        client = await NetSapiensClient.from_credential(
            mapping.destination_credential_id, session, redis
        )
        run.validation_report = await validate_run(
            session,
            migration_run_id=run_id,
            dest_domain=mapping.destination_domain,
            destination_client=client,
        )
    except Exception as exc:
        log.exception("re-validate failed run_id=%s", run_id)
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            f"Validation failed: {type(exc).__name__}: {exc}",
        ) from exc

    await session.commit()
    return MigrationRunDetail.model_validate(run)
