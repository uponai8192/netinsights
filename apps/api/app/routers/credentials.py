"""Tenant credential endpoints.

POST   /api/credentials                       — create + validation-probe
GET    /api/credentials                       — list non-deleted in current tenant
GET    /api/credentials/{id}                  — fetch one
DELETE /api/credentials/{id}                  — soft-delete + zero blobs
POST   /api/credentials/{id}/probe            — re-run validation probe

The four encrypted-blob columns are never serialized into any response.
`CredentialResponse` enumerates safe fields explicitly so a future reader
cannot accidentally add a blob to the wire shape.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import require_role
from app.db.session import get_session
from app.models.platform_credential import PlatformCredential
from app.models.user import User
from app.services import credentials as credentials_service
from app.services.netsapiens_probe import ProbeResult

router = APIRouter(prefix="/api/credentials", tags=["credentials"])


# ----- request / response models ---------------------------------------------


_OAUTH_REQUIRED = ("client_id", "client_secret", "username", "password")
_API_KEY_REQUIRED = ("api_key",)


class CredentialCreate(BaseModel):
    label: str = Field(min_length=1, max_length=120)
    role: Literal["source", "destination"]
    base_url: str = Field(min_length=1, max_length=512)
    auth_method: Literal["oauth2_password_grant", "api_key"]
    secret_payload: str = Field(min_length=1)
    # Phase 4-MVP 2026-06-01: per-credential portal scraper auth used
    # by the AA portal writer for destination credentials. Optional —
    # when blank the AA writer falls back to ATLANTECH_PORTAL_PASSWORD
    # env var (the operator-default for single-tenant deployments).
    # Multi-tenant deployments set these per destination credential.
    portal_username: str | None = Field(default=None, max_length=200)
    portal_password: str | None = Field(default=None, max_length=512)
    # 2026-06-22: Atlantech's v2 API on core1-rkv requires a ``reseller``
    # parameter on /ns-api/v2/domains writes. Operator-visible value
    # (e.g., ``My-VoIP``). Leave blank for platforms that don't need it.
    reseller: str | None = Field(default=None, max_length=200)

    @field_validator("base_url")
    @classmethod
    def _https_only(cls, v: str) -> str:
        v = v.strip()
        if not v.startswith("https://"):
            raise ValueError("base_url must start with https://")
        return v

    @model_validator(mode="after")
    def _validate_secret_payload_shape(self) -> CredentialCreate:
        """Defense-in-depth at the schema layer.

        The probe also parses the JSON and reports missing keys, but a
        malformed payload is a user typo, not an auth-failure scenario.
        Rejecting at submission time gives the client a clear 422 instead
        of a 201-with-failure that leaves a half-broken row in the DB.
        """
        try:
            payload = json.loads(self.secret_payload)
        except json.JSONDecodeError as exc:
            raise ValueError(f"secret_payload is not valid JSON: {exc.msg}") from exc

        if not isinstance(payload, dict):
            raise ValueError("secret_payload must be a JSON object")

        if self.auth_method == "oauth2_password_grant":
            required = _OAUTH_REQUIRED
        else:
            required = _API_KEY_REQUIRED

        for key in required:
            value = payload.get(key)
            if not isinstance(value, str) or not value:
                raise ValueError(f"secret_payload missing required key {key!r}")
        return self


class ProbeResultModel(BaseModel):
    status: Literal["ok", "failed"]
    error: str | None = None
    latency_ms: int
    http_status: int | None = None
    checked_at: datetime


class CredentialResponse(BaseModel):
    id: UUID
    label: str
    role: str
    base_url: str
    auth_method: str
    last_validated_at: datetime | None
    last_validation_error: str | None
    rate_limit_rps: int | None
    rate_limit_burst: int | None
    created_at: datetime
    updated_at: datetime
    # Phase 4-MVP 2026-06-01: portal scraper auth on the credential.
    # portal_username is surfaced as a string (it's a userid, not a
    # secret); portal_password is WRITE-only — never returned. The
    # UI shows `portal_credentials_set` so it can render a "configured"
    # affordance + a "change" form without round-tripping the secret.
    portal_username: str | None
    portal_credentials_set: bool
    reseller: str | None


class CredentialCreateResponse(BaseModel):
    credential: CredentialResponse
    probe: ProbeResultModel


class CredentialUpdate(BaseModel):
    """PATCH body for /credentials/{id}. All fields optional; absent
    means "no change". Live-surfaced 2026-06-18 — operators were
    deleting + recreating credentials to update a rotated base_url
    (Atlantech's portal URL change), which orphaned mappings.

    Field semantics:
      - ``label`` / ``base_url`` / ``provisioning_core_server``:
        absent = no change; non-null value = replace.
      - ``rate_limit_rps`` / ``rate_limit_burst``: absent = no change;
        explicit ``null`` = clear (NULL the column); integer = replace.
      - ``secret_payload``: absent = no change; non-empty JSON object
        string (same shape as create) = re-encrypt and rotate. Empty
        string is rejected.

    Auth method, role, and tenant cannot be changed — they're keyed
    into the encrypted payload format / ownership and rotating them
    is unsafe enough to require explicit delete-recreate.
    """

    model_config = ConfigDict(extra="forbid")
    label: str | None = Field(default=None, min_length=1, max_length=120)
    base_url: str | None = Field(default=None, min_length=1, max_length=512)
    rate_limit_rps: int | None = Field(default=None, ge=1, le=1000)
    rate_limit_burst: int | None = Field(default=None, ge=1, le=10000)
    provisioning_core_server: str | None = Field(default=None, max_length=200)
    reseller: str | None = Field(default=None, max_length=200)
    secret_payload: str | None = Field(default=None, min_length=1)

    # Absent vs. explicit-null disambiguation for clearable fields
    # (rate_limit_rps, rate_limit_burst, provisioning_core_server) is
    # done at the route via Pydantic v2's ``body.model_fields_set``.

    @field_validator("base_url")
    @classmethod
    def _https_only(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        if not v.startswith("https://"):
            raise ValueError("base_url must start with https://")
        return v

    @model_validator(mode="after")
    def _validate_secret_payload_shape(self) -> CredentialUpdate:
        """Same shape check as CredentialCreate, but only when present.
        Auth method is not in this payload — we read it off the row in
        the service layer, so the route can't pre-validate the required
        keys. We at least confirm it parses as a JSON object."""
        if self.secret_payload is None:
            return self
        try:
            payload = json.loads(self.secret_payload)
        except json.JSONDecodeError as exc:
            raise ValueError(f"secret_payload is not valid JSON: {exc.msg}") from exc
        if not isinstance(payload, dict):
            raise ValueError("secret_payload must be a JSON object")
        return self


class CredentialUpdateResponse(BaseModel):
    credential: CredentialResponse
    probe: ProbeResultModel | None = None


class CredentialPortalAuthUpdate(BaseModel):
    """PATCH body for /credentials/{id}/portal-auth.

    Both fields optional. ``None`` means "no change"; ``""`` means
    "clear". A non-empty string sets the new value. portal_password is
    write-only; the response is the full CredentialResponse with
    portal_credentials_set updated.
    """

    model_config = ConfigDict(extra="forbid")
    portal_username: str | None = None
    portal_password: str | None = None


class DefaultMappingResponse(BaseModel):
    """Default mapping rule attached to a source credential. Returned for
    GET; all four payload fields are None when the rule isn't configured.

    is_configured is a derived convenience for the UI: it's True iff the
    rule is complete enough that capture-mapping can materialize a row
    without the operator needing to fill anything in. Mirrors
    DefaultMappingSnapshot.is_configured in the service layer.
    """

    credential_id: UUID
    destination_credential_id: UUID | None
    same_domain_name: bool | None
    postscript_strategy: Literal["keep", "override"] | None
    destination_postscript: str | None
    source_postscript: str | None
    is_configured: bool


class DefaultMappingUpdate(BaseModel):
    """PUT payload for the default mapping rule. All fields required; pass
    null for destination_credential_id / destination_postscript when not
    applicable. To clear the rule, PUT with same_domain_name=true,
    postscript_strategy='keep', and the postscript fields null — this is a
    no-op equivalent and avoids a separate DELETE."""

    destination_credential_id: UUID | None = None
    same_domain_name: bool
    postscript_strategy: Literal["keep", "override"]
    destination_postscript: str | None = None
    # Optional; only meaningful with strategy='override'. When set,
    # ``capture-mapping`` strips this suffix from the source domain
    # before appending destination_postscript. Null = append-only.
    source_postscript: str | None = None


# ----- helpers ----------------------------------------------------------------


def _to_response(row: PlatformCredential) -> CredentialResponse:
    return CredentialResponse(
        id=row.id,
        label=row.label,
        role=row.role,
        base_url=row.base_url,
        auth_method=row.auth_method,
        last_validated_at=row.last_validated_at,
        last_validation_error=row.last_validation_error,
        rate_limit_rps=row.rate_limit_rps,
        rate_limit_burst=row.rate_limit_burst,
        created_at=row.created_at,
        updated_at=row.updated_at,
        portal_username=row.portal_username,
        portal_credentials_set=row.portal_password_encrypted is not None,
        reseller=row.reseller,
    )


def _probe_to_model(probe: ProbeResult, *, checked_at: datetime | None = None) -> ProbeResultModel:
    return ProbeResultModel(
        status="ok" if probe.success else "failed",
        error=probe.error,
        latency_ms=probe.latency_ms,
        http_status=probe.http_status,
        checked_at=checked_at or datetime.now(UTC),
    )


def _client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def _user_agent(request: Request) -> str | None:
    return request.headers.get("user-agent")


# ----- routes -----------------------------------------------------------------


@router.post(
    "",
    response_model=CredentialCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_credential_endpoint(
    body: CredentialCreate,
    request: Request,
    user: User = Depends(require_role("tenant_user")),
    session: AsyncSession = Depends(get_session),
) -> CredentialCreateResponse:
    row, probe = await credentials_service.create_credential(
        session,
        label=body.label,
        role=body.role,
        base_url=body.base_url,
        auth_method=body.auth_method,
        secret_payload=body.secret_payload,
        created_by_user_id=user.id,
        actor_role=user.role,
        ip=_client_ip(request),
        user_agent=_user_agent(request),
        portal_username=body.portal_username,
        portal_password=body.portal_password,
        reseller=body.reseller,
    )
    await session.commit()
    await session.refresh(row)
    return CredentialCreateResponse(
        credential=_to_response(row),
        probe=_probe_to_model(
            probe,
            checked_at=row.last_validated_at if probe.success else datetime.now(UTC),
        ),
    )


@router.get("", response_model=list[CredentialResponse])
async def list_credentials_endpoint(
    _user: User = Depends(require_role("tenant_user")),
    session: AsyncSession = Depends(get_session),
) -> list[CredentialResponse]:
    rows = await credentials_service.list_credentials(session)
    return [_to_response(r) for r in rows]


@router.patch("/{credential_id}", response_model=CredentialUpdateResponse)
async def patch_credential_endpoint(
    credential_id: UUID,
    body: CredentialUpdate,
    request: Request,
    user: User = Depends(require_role("tenant_user")),
    session: AsyncSession = Depends(get_session),
) -> CredentialUpdateResponse:
    """General-purpose credential edit. See ``CredentialUpdate`` for
    field semantics. Replaces the soft-delete + recreate workaround
    operators used when a platform's URL rotated — which orphaned
    mappings referencing the old credential id.

    When ``base_url`` or ``secret_payload`` changes, the new
    combination is re-probed before commit and the probe result is
    surfaced in the response (same shape as create).
    """
    # Distinguish "absent" from "explicit null" for the clearable
    # fields via Pydantic v2's ``model_fields_set``: a key is in the
    # set iff the client sent it (regardless of value), so we can tell
    # "client sent null = clear" from "client omitted the field = no
    # change". Both look like ``None`` on the model itself.
    present = body.model_fields_set
    reset_rps = "rate_limit_rps" in present and body.rate_limit_rps is None
    reset_burst = "rate_limit_burst" in present and body.rate_limit_burst is None
    reset_core = "provisioning_core_server" in present and body.provisioning_core_server is None
    reset_reseller = "reseller" in present and body.reseller is None

    result = await credentials_service.update_credential(
        session,
        credential_id=credential_id,
        label=body.label,
        base_url=body.base_url,
        rate_limit_rps=body.rate_limit_rps,
        rate_limit_burst=body.rate_limit_burst,
        provisioning_core_server=body.provisioning_core_server,
        reseller=body.reseller,
        secret_payload=body.secret_payload,
        actor_user_id=user.id,
        actor_role=user.role,
        ip=_client_ip(request),
        user_agent=_user_agent(request),
        _reset_rate_limit_rps=reset_rps,
        _reset_rate_limit_burst=reset_burst,
        _reset_provisioning_core_server=reset_core,
        _reset_reseller=reset_reseller,
    )
    if result is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "credential not found")
    row, probe = result
    await session.commit()
    await session.refresh(row)
    return CredentialUpdateResponse(
        credential=_to_response(row),
        probe=(
            _probe_to_model(
                probe,
                checked_at=row.last_validated_at if probe.success else datetime.now(UTC),
            )
            if probe is not None
            else None
        ),
    )


@router.patch("/{credential_id}/portal-auth", response_model=CredentialResponse)
async def patch_credential_portal_auth_endpoint(
    credential_id: UUID,
    body: CredentialPortalAuthUpdate,
    request: Request,
    user: User = Depends(require_role("tenant_user")),
    session: AsyncSession = Depends(get_session),
) -> CredentialResponse:
    """Update an existing credential's portal scraper auth (only).

    Narrow PATCH that lets operators set / rotate / clear the
    portal_username + portal_password on a credential without
    delete-recreate. Other fields (label, base_url, the main API
    auth secret) are not touched.
    """
    row = await credentials_service.update_credential_portal_auth(
        session,
        credential_id=credential_id,
        portal_username=body.portal_username,
        portal_password=body.portal_password,
        actor_user_id=user.id,
        actor_role=user.role,
        ip=_client_ip(request),
        user_agent=_user_agent(request),
    )
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "credential not found")
    await session.commit()
    return _to_response(row)


@router.get("/{credential_id}", response_model=CredentialResponse)
async def get_credential_endpoint(
    credential_id: UUID,
    _user: User = Depends(require_role("tenant_user")),
    session: AsyncSession = Depends(get_session),
) -> CredentialResponse:
    row = await credentials_service.get_credential(session, credential_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "credential not found")
    return _to_response(row)


@router.delete("/{credential_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_credential_endpoint(
    credential_id: UUID,
    request: Request,
    user: User = Depends(require_role("tenant_user")),
    session: AsyncSession = Depends(get_session),
) -> None:
    ok = await credentials_service.delete_credential(
        session,
        credential_id,
        deleted_by_user_id=user.id,
        actor_role=user.role,
        ip=_client_ip(request),
        user_agent=_user_agent(request),
    )
    if not ok:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "credential not found")
    await session.commit()


@router.get(
    "/{credential_id}/default-mapping",
    response_model=DefaultMappingResponse,
)
async def get_default_mapping_endpoint(
    credential_id: UUID,
    _user: User = Depends(require_role("tenant_user")),
    session: AsyncSession = Depends(get_session),
) -> DefaultMappingResponse:
    snap = await credentials_service.get_default_mapping(session, credential_id)
    if snap is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "credential not found")
    return DefaultMappingResponse(
        credential_id=snap.credential_id,
        destination_credential_id=snap.destination_credential_id,
        same_domain_name=snap.same_domain_name,
        postscript_strategy=snap.postscript_strategy,  # type: ignore[arg-type]
        destination_postscript=snap.destination_postscript,
        source_postscript=snap.source_postscript,
        is_configured=snap.is_configured,
    )


@router.put(
    "/{credential_id}/default-mapping",
    response_model=DefaultMappingResponse,
)
async def set_default_mapping_endpoint(
    credential_id: UUID,
    body: DefaultMappingUpdate,
    request: Request,
    user: User = Depends(require_role("tenant_user")),
    session: AsyncSession = Depends(get_session),
) -> DefaultMappingResponse:
    try:
        snap = await credentials_service.set_default_mapping(
            session,
            credential_id,
            destination_credential_id=body.destination_credential_id,
            same_domain_name=body.same_domain_name,
            postscript_strategy=body.postscript_strategy,
            destination_postscript=body.destination_postscript,
            source_postscript=body.source_postscript,
            actor_user_id=user.id,
            actor_role=user.role,
            ip=_client_ip(request),
            user_agent=_user_agent(request),
        )
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    if snap is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "credential not found")
    await session.commit()
    return DefaultMappingResponse(
        credential_id=snap.credential_id,
        destination_credential_id=snap.destination_credential_id,
        same_domain_name=snap.same_domain_name,
        postscript_strategy=snap.postscript_strategy,  # type: ignore[arg-type]
        destination_postscript=snap.destination_postscript,
        source_postscript=snap.source_postscript,
        is_configured=snap.is_configured,
    )


@router.post("/{credential_id}/probe", response_model=ProbeResultModel)
async def probe_credential_endpoint(
    credential_id: UUID,
    request: Request,
    user: User = Depends(require_role("tenant_user")),
    session: AsyncSession = Depends(get_session),
) -> ProbeResultModel:
    result = await credentials_service.reprobe_credential(
        session,
        credential_id,
        actor_user_id=user.id,
        actor_role=user.role,
        ip=_client_ip(request),
        user_agent=_user_agent(request),
    )
    if result is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "credential not found")
    row, probe = result
    await session.commit()
    return _probe_to_model(
        probe,
        checked_at=row.last_validated_at if probe.success else datetime.now(UTC),
    )
