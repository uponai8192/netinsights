"""Tenant settings endpoints.

GET    /api/tenant/settings   — current settings snapshot
PATCH  /api/tenant/settings   — partial update

Generic settings surface: future settings land as new fields on
`TenantSettingsResponse` / `TenantSettingsUpdate` and a corresponding
field on `TenantSettingsSnapshot` in the service layer. The PATCH body's
`extra='forbid'` config rejects unknown fields at the schema layer,
which paired with the service-layer field-name validation gives
defense-in-depth.

Both routes are gated to `tenant_user`. uponai_admin accounts have no
tenant_id and get 403 from `require_role`. See PRODUCT_SPEC.md § 2.3.1
for the design rationale on plaintext storage of `default_user_password`.

Phase 4-MVP additions (2026-05-29):
- ``cloud_softphone_cid`` (display field for the Acrobits white-label CID)
- ``smtp_{from_address,hostname,port,username}`` + ``smtp_password``
  override the operator-wide env vars in the domain writer.
- ``smtp_password`` is WRITE-ONLY: PATCH accepts plaintext, GET never
  returns it. The response exposes ``smtp_password_set: bool`` so the UI
  can show "configured" without round-tripping the secret.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import require_role
from app.db.session import get_session
from app.models.user import User
from app.services import tenant_settings as tenant_settings_service

router = APIRouter(prefix="/api/tenant/settings", tags=["tenant-settings"])


class TenantSettingsResponse(BaseModel):
    """Full settings snapshot. Mirrors `TenantSettingsSnapshot` 1:1.

    ``smtp_password_set`` is a derived bool — the plaintext SMTP
    password never round-trips back to the client. The UI uses this to
    render a "configured / not configured" state and lets the operator
    overwrite it with a new value.
    """

    default_user_password: str
    cloud_softphone_cid: str | None
    outbound_proxy_server: str | None
    smtp_from_address: str | None
    smtp_hostname: str | None
    smtp_port: str | None
    smtp_username: str | None
    smtp_password_set: bool


class TenantSettingsUpdate(BaseModel):
    """Partial update body.

    All fields optional; omitted = no-change. ``extra='forbid'`` rejects
    unknown fields with 422 at the schema layer.

    ``smtp_password`` is the WRITE-only counterpart to
    ``smtp_password_set`` on the response: plaintext on the way in,
    encrypted via ``encrypt_credential`` server-side. Sending ``""``
    (empty string) clears it.
    """

    model_config = ConfigDict(extra="forbid")
    default_user_password: str | None = None
    cloud_softphone_cid: str | None = None
    outbound_proxy_server: str | None = None
    smtp_from_address: str | None = None
    smtp_hostname: str | None = None
    smtp_port: str | None = None
    smtp_username: str | None = None
    smtp_password: str | None = None


def _client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def _user_agent(request: Request) -> str | None:
    return request.headers.get("user-agent")


def _to_response(
    snapshot: tenant_settings_service.TenantSettingsSnapshot,
) -> TenantSettingsResponse:
    return TenantSettingsResponse(
        default_user_password=snapshot.default_user_password,
        cloud_softphone_cid=snapshot.cloud_softphone_cid,
        outbound_proxy_server=snapshot.outbound_proxy_server,
        smtp_from_address=snapshot.smtp_from_address,
        smtp_hostname=snapshot.smtp_hostname,
        smtp_port=snapshot.smtp_port,
        smtp_username=snapshot.smtp_username,
        smtp_password_set=snapshot.smtp_password_set,
    )


@router.get("", response_model=TenantSettingsResponse)
async def get_settings_endpoint(
    _user: User = Depends(require_role("tenant_user")),
    session: AsyncSession = Depends(get_session),
) -> TenantSettingsResponse:
    snapshot = await tenant_settings_service.get_tenant_settings(session)
    return _to_response(snapshot)


@router.patch("", response_model=TenantSettingsResponse)
async def patch_settings_endpoint(
    body: TenantSettingsUpdate,
    request: Request,
    user: User = Depends(require_role("tenant_user")),
    session: AsyncSession = Depends(get_session),
) -> TenantSettingsResponse:
    updates = body.model_dump(exclude_unset=True)
    try:
        snapshot = await tenant_settings_service.update_tenant_settings(
            session,
            updates=updates,
            actor_user_id=user.id,
            actor_role=user.role,
            ip=_client_ip(request),
            user_agent=_user_agent(request),
        )
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    await session.commit()
    return _to_response(snapshot)
