"""NetInsights office-manager portal — live read + write views over a
NetSapiens v2 domain.

Every endpoint is scoped to one platform credential (``credential_id``)
and one domain (``domain``). The credential is loaded through the
tenant-scoped session, so only the caller's own tenant's credentials
are reachable. Auth + error normalization mirror
``routers/source_domains.py`` exactly:

  - 404 if the credential does not exist in the caller's tenant.
  - 400 if the credential exists but is unsupported (auth_method the
    v2 client does not implement).
  - 404 if the NetSapiens platform returns 404 for the target entity.
  - 502 if the source platform rejects auth, returns a non-JSON body,
    or otherwise fails the call.

All endpoints require ``tenant_user`` (the only tenant-scoped role in
this system; ``uponai_admin`` reaches them while impersonating, matching
every other tenant-scoped router). Writes are PUTs guarded by the same
role gate as the rest of the tenant surface.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import require_role
from app.cache import get_redis
from app.db.session import get_session
from app.engine.netsapiens.client import NetSapiensClient
from app.engine.netsapiens.errors import (
    NetSapiensAuthError,
    NetSapiensError,
    NetSapiensInvalidResponse,
    NetSapiensNotFound,
)
from app.models.user import User
from app.services.credentials import get_credential

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/office-manager", tags=["office-manager"])


# ---------------------------------------------------------------------------
# Compact response schemas
# ---------------------------------------------------------------------------


class OfficeUserSchema(BaseModel):
    """Compact user list/row view for the NetInsights Users page."""

    extension: str
    name: str | None = None
    email: str | None = None
    department: str | None = None
    recording_enabled: bool | None = None


class OfficeCallQueueSchema(BaseModel):
    """Compact call-queue list/row view for the NetInsights Call Queues page."""

    extension: str
    description: str | None = None
    dispatch_type: str | None = None
    max_wait_timeout_minutes: int | None = None
    recording_enabled: bool | None = None


class OfficeAutoAttendantSchema(BaseModel):
    """Compact read-only auto-attendant row for the NetInsights AA page."""

    name: str
    user_ext: str
    starting_prompt: str | None = None
    timeframes: list[str] = Field(default_factory=list)


class UserUpdateRequest(BaseModel):
    """Allowed editable user fields (NetInsights Users edit form).

    Only a curated subset is exposed to the office-manager UI. Fields
    left as None are omitted from the PUT body so a partial edit does
    not clobber unset values.
    """

    name_first_name: str | None = None
    name_last_name: str | None = None
    email: str | None = None
    department: str | None = None
    caller_id_name: str | None = None
    caller_id_number: str | None = None

    def to_ns_changes(self) -> dict[str, Any]:
        mapping = {
            "name-first-name": self.name_first_name,
            "name-last-name": self.name_last_name,
            "email": self.email,
            "department": self.department,
            "caller-id-name": self.caller_id_name,
            "caller-id-number": self.caller_id_number,
        }
        return {k: v for k, v in mapping.items() if v is not None}


class CallQueueUpdateRequest(BaseModel):
    """Allowed editable call-queue fields (NetInsights Call Queues edit form)."""

    description: str | None = None
    max_wait_timeout_minutes: int | None = None
    agent_dispatch_timeout_seconds: int | None = None

    def to_ns_changes(self) -> dict[str, Any]:
        mapping = {
            "description": self.description,
            "callqueue-max-wait-timeout-minutes": self.max_wait_timeout_minutes,
            "callqueue-agent-dispatch-timeout-seconds": self.agent_dispatch_timeout_seconds,
        }
        return {k: v for k, v in mapping.items() if v is not None}


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


async def _build_client(
    credential_id: UUID, session: AsyncSession
) -> NetSapiensClient:
    """Load + validate the credential, return a bound NetSapiensClient.

    Raises HTTPException(404) if the credential is not in this tenant,
    HTTPException(400) if the credential is unsupported.
    """
    redis = get_redis()
    credential = await get_credential(session, credential_id)
    if credential is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            f"Credential {credential_id} not found in this tenant",
        )
    try:
        return await NetSapiensClient.from_credential(credential_id, session, redis)
    except NetSapiensError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc


def _map_ns_error(exc: NetSapiensError, *, context: str) -> HTTPException:
    """Normalize an NS-API error into an HTTPException (404 / 502)."""
    if isinstance(exc, NetSapiensNotFound):
        return HTTPException(status.HTTP_404_NOT_FOUND, f"{context}: not found on platform")
    if isinstance(exc, NetSapiensAuthError):
        log.warning("office-manager.auth_failed context=%s message=%s", context, exc)
        return HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            f"Source platform rejected the credential: {exc}",
        )
    if isinstance(exc, NetSapiensInvalidResponse):
        return HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            f"Source platform returned an unexpected response: {exc}",
        )
    return HTTPException(
        status.HTTP_502_BAD_GATEWAY,
        f"Source platform call failed ({context}): {exc}",
    )


def _recording_enabled(recording_configuration: str | None) -> bool | None:
    """Best-effort interpretation of NetSapiens ``recording-configuration``.

    The field is a string across platforms (e.g. "yes"/"no", "always",
    "never", "" or None). We surface a tri-state: None when absent,
    else True unless it reads as an explicit off value.
    """
    if recording_configuration is None:
        return None
    val = recording_configuration.strip().lower()
    if val == "":
        return None
    return val not in ("no", "never", "off", "disabled", "0", "false")


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------


@router.get("/users", response_model=list[OfficeUserSchema])
async def list_office_users(
    credential_id: UUID = Query(...),
    domain: str = Query(..., min_length=1),
    _user: User = Depends(require_role("tenant_user")),
    session: AsyncSession = Depends(get_session),
) -> list[OfficeUserSchema]:
    client = await _build_client(credential_id, session)
    try:
        users = await client.list_users(domain)
    except NetSapiensError as exc:
        raise _map_ns_error(exc, context="list users") from exc

    out: list[OfficeUserSchema] = []
    for u in users:
        first = (u.name_first_name or "").strip()
        last = (u.name_last_name or "").strip()
        full = " ".join(p for p in (first, last) if p) or None
        out.append(
            OfficeUserSchema(
                extension=u.user,
                name=full,
                email=u.email,
                department=u.department,
                recording_enabled=_recording_enabled(u.recording_configuration),
            )
        )
    return out


@router.get("/users/{ext}")
async def get_office_user(
    ext: str,
    credential_id: UUID = Query(...),
    domain: str = Query(..., min_length=1),
    _user: User = Depends(require_role("tenant_user")),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    client = await _build_client(credential_id, session)
    try:
        record = await client.get_user(domain, ext)
    except NetSapiensError as exc:
        raise _map_ns_error(exc, context=f"get user {ext}") from exc
    # Return the full model as a dict (aliases preserved) so the edit
    # form can read every field, including the raw extra bag.
    return record.model_dump(by_alias=True, mode="json")


@router.put("/users/{ext}")
async def update_office_user(
    ext: str,
    body: UserUpdateRequest,
    credential_id: UUID = Query(...),
    domain: str = Query(..., min_length=1),
    _user: User = Depends(require_role("tenant_user")),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    changes = body.to_ns_changes()
    if not changes:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "No editable fields provided.",
        )
    client = await _build_client(credential_id, session)
    try:
        record = await client.update_user(domain, ext, changes)
    except NetSapiensError as exc:
        raise _map_ns_error(exc, context=f"update user {ext}") from exc
    return record.model_dump(by_alias=True, mode="json")


# ---------------------------------------------------------------------------
# Call queues
# ---------------------------------------------------------------------------


@router.get("/call-queues", response_model=list[OfficeCallQueueSchema])
async def list_office_call_queues(
    credential_id: UUID = Query(...),
    domain: str = Query(..., min_length=1),
    _user: User = Depends(require_role("tenant_user")),
    session: AsyncSession = Depends(get_session),
) -> list[OfficeCallQueueSchema]:
    client = await _build_client(credential_id, session)
    try:
        queues = await client.list_call_queues(domain)
    except NetSapiensError as exc:
        raise _map_ns_error(exc, context="list call queues") from exc

    return [
        OfficeCallQueueSchema(
            extension=q.callqueue,
            description=q.description,
            dispatch_type=q.callqueue_dispatch_type,
            max_wait_timeout_minutes=q.callqueue_max_wait_timeout_minutes,
            recording_enabled=_recording_enabled(q.recording_configuration),
        )
        for q in queues
    ]


@router.put("/call-queues/{ext}")
async def update_office_call_queue(
    ext: str,
    body: CallQueueUpdateRequest,
    credential_id: UUID = Query(...),
    domain: str = Query(..., min_length=1),
    _user: User = Depends(require_role("tenant_user")),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    changes = body.to_ns_changes()
    if not changes:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "No editable fields provided.",
        )
    client = await _build_client(credential_id, session)
    try:
        record = await client.update_call_queue(domain, ext, changes)
    except NetSapiensError as exc:
        raise _map_ns_error(exc, context=f"update call queue {ext}") from exc
    return record.model_dump(by_alias=True, mode="json")


# ---------------------------------------------------------------------------
# Auto attendants (read-only)
# ---------------------------------------------------------------------------


@router.get("/auto-attendants", response_model=list[OfficeAutoAttendantSchema])
async def list_office_auto_attendants(
    credential_id: UUID = Query(...),
    domain: str = Query(..., min_length=1),
    _user: User = Depends(require_role("tenant_user")),
    session: AsyncSession = Depends(get_session),
) -> list[OfficeAutoAttendantSchema]:
    client = await _build_client(credential_id, session)
    try:
        attendants = await client.list_auto_attendants(domain)
    except NetSapiensError as exc:
        raise _map_ns_error(exc, context="list auto attendants") from exc

    return [
        OfficeAutoAttendantSchema(
            name=a.attendant_name,
            user_ext=a.source_user_ext,
            starting_prompt=a.starting_prompt,
            timeframes=a.timeframes,
        )
        for a in attendants
    ]


# ---------------------------------------------------------------------------
# Call history (CDRs)
# ---------------------------------------------------------------------------


@router.get("/call-history")
async def list_office_call_history(
    credential_id: UUID = Query(...),
    domain: str = Query(..., min_length=1),
    datetime_start: str = Query(
        ...,
        description="RFC3339 UTC start, e.g. 2023-11-27T13:00:00Z",
    ),
    datetime_end: str = Query(
        ...,
        description="RFC3339 UTC end, e.g. 2023-11-27T14:00:00Z",
    ),
    type: str | None = Query(
        None,
        description="Optional CDR type: Inbound|Outbound|On-net|Off-net|Missed|Received",
    ),
    limit: int = Query(100, ge=1, le=1000),
    _user: User = Depends(require_role("tenant_user")),
    session: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    """Live Call Detail Records for a date range. Returns raw CDR dicts
    (fields vary by platform). ``domain`` is accepted for parity with the
    other office-manager endpoints and to scope the operator's mental
    model; CDR visibility itself is governed by the credential."""
    client = await _build_client(credential_id, session)
    try:
        return await client.list_cdrs(
            datetime_start=datetime_start,
            datetime_end=datetime_end,
            cdr_type=type,
            limit=limit,
        )
    except NetSapiensError as exc:
        raise _map_ns_error(exc, context="list call history") from exc
