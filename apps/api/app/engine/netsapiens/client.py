"""NetSapiensClient — the single typed read-side gateway to a NetSapiens v2
platform. Phase 2 is read-only against NetSapiens; this class has no write
methods. Phase 3+ adds the destination-write layer as a separate class.

One client per (credential, http transport) pair. Auth is handled
transparently via the Redis token cache (see ``auth.py``). On 401 mid-
request, the cache is invalidated and the call retries once with a fresh
token; persistent 401 surfaces as ``NetSapiensAuthError``.

URL-path construction lives in ``paths.py`` so endpoint shape changes
(e.g., the still-unknown device path) don't require touching this file.

Tests swap ``_make_client`` for an ``httpx.AsyncClient`` with a
``MockTransport`` — mirrors the pattern established in
``app/services/netsapiens_probe.py``.
"""

from __future__ import annotations

import json
import logging
from typing import Any
from urllib.parse import urlparse
from uuid import UUID

import httpx
import redis.asyncio as redis_async
from pydantic import TypeAdapter
from sqlalchemy.ext.asyncio import AsyncSession

from app.engine.netsapiens.auth import (
    _decrypt_secret_payload,
    _TokenState,
    get_access_token,
)
from app.engine.netsapiens.errors import (
    NetSapiensAuthError,
    NetSapiensError,
    NetSapiensInvalidResponse,
    NetSapiensNotFound,
    NetSapiensRateLimit,
    NetSapiensServerError,
    NetSapiensTimeout,
)
from app.engine.netsapiens.models import (
    Address,
    AnswerRule,
    AutoAttendant,
    AutoAttendantDetail,
    CallQueue,
    CallQueueAgent,
    DialRule,
    Domain,
    Phone,
    PhoneNumber,
    TimeFrame,
    User,
    UserDevice,
)
from app.engine.netsapiens.paths import (
    addresses_path,
    agents_path,
    auto_attendant_detail_path,
    auto_attendants_path,
    call_queue_detail_path,
    call_queues_path,
    cdrs_path,
    dial_rules_path,
    domain_path,
    domains_path,
    phone_number_detail_path,
    phone_numbers_path,
    phones_path,
    time_frames_path,
    user_answer_rules_path,
    user_detail_path,
    user_devices_path,
    users_path,
)
from app.engine.netsapiens.rate_limiter import DEFAULT_BURST, DEFAULT_RPS, acquire
from app.models.platform_credential import PlatformCredential
from app.services.credentials import get_credential

log = logging.getLogger(__name__)

# TypeAdapter is the Pydantic v2 way to validate against a discriminated-
# union type alias (TimeFrame = Annotated[A | B, Discriminator(...)]).
# A class's ``model_validate`` doesn't exist on an annotated union.
_TIME_FRAME_ADAPTER: TypeAdapter[TimeFrame] = TypeAdapter(TimeFrame)

# Per Phase 2-i refinement: read timeout is the load-bearing one for
# paginated lists on populated domains.
DEFAULT_TIMEOUT = httpx.Timeout(connect=5.0, read=30.0, write=5.0, pool=5.0)

# Pagination page size. NetSapiens accepts ?start=N&limit=N (1-indexed).
# 100 is a defensive default; if upstream caps differ, the auto-paginator
# stops when a page comes back shorter than requested.
_DEFAULT_PAGE_LIMIT = 100


def _make_client(
    timeout: httpx.Timeout,
    transport: httpx.AsyncBaseTransport | None = None,
) -> httpx.AsyncClient:
    """Construct the per-request httpx client.

    Indirection lives here so tests can monkeypatch this module to return a
    client with a ``MockTransport`` — same pattern as
    ``app/services/netsapiens_probe.py``.
    """
    return httpx.AsyncClient(timeout=timeout, transport=transport)


def _strip_api_suffix(base_url: str) -> str:
    """Trim a trailing /ns-api/v2 from base_url so we can prepend our own paths."""
    u = base_url.rstrip("/")
    suffix = "/ns-api/v2"
    if u.endswith(suffix):
        u = u[: -len(suffix)]
    return u.rstrip("/")


class NetSapiensClient:
    """Read-only NetSapiens v2 API gateway scoped to one PlatformCredential.

    Construct via ``NetSapiensClient.from_credential(credential_id, session,
    redis)`` from a route or service. The factory loads the credential row,
    handles tenant context, and pairs it with the shared async Redis client.
    """

    def __init__(
        self,
        credential: PlatformCredential,
        redis: redis_async.Redis,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: httpx.Timeout = DEFAULT_TIMEOUT,
        rps: int = DEFAULT_RPS,
        burst: int = DEFAULT_BURST,
    ):
        self._credential = credential
        self._redis = redis
        self._transport = transport
        self._timeout = timeout
        self._base_origin = _strip_api_suffix(credential.base_url)
        # Netloc used as the token-bucket key (ARCHITECTURE.md § 11.2).
        self._host = urlparse(credential.base_url).netloc
        # Outbound rate-limit parameters (NETSAPIENS_API_SPEC.md § 5.4).
        self._rps = rps
        self._burst = burst
        # Per-instance token cache (in-memory only; process restart
        # triggers fresh password grant on next call).
        self._token_state: _TokenState | None = None

    @classmethod
    async def from_credential(
        cls,
        credential_id: UUID,
        session: AsyncSession,
        redis: redis_async.Redis,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: httpx.Timeout = DEFAULT_TIMEOUT,
    ) -> NetSapiensClient:
        cred = await get_credential(session, credential_id)
        if cred is None:
            raise NetSapiensError(f"Credential {credential_id} not found in this tenant")
        if cred.auth_method not in ("oauth2_password_grant", "api_key"):
            # Surface unknown auth methods clearly rather than silently
            # mis-authing. The two we support are intentional and
            # symmetrical with services/netsapiens_probe.py.
            raise NetSapiensError(
                f"Credential auth_method '{cred.auth_method}' is not supported "
                "by the NetSapiens client. Supported: oauth2_password_grant, api_key."
            )
        # Resolve outbound rate-limit config (NETSAPIENS_API_SPEC.md § 5.4).
        # NULL -> use defaults; only rps set -> burst defaults to 2 x rps.
        rps = cred.rate_limit_rps or DEFAULT_RPS
        burst = cred.rate_limit_burst or (2 * rps)
        return cls(cred, redis, transport=transport, timeout=timeout, rps=rps, burst=burst)

    # ----- public methods --------------------------------------------------

    async def get_domain(self, domain_name: str) -> Domain:
        body = await self._request_json("GET", domain_path(domain_name))
        if not isinstance(body, dict):
            raise NetSapiensInvalidResponse(
                f"GET {domain_path(domain_name)} returned non-object body"
            )
        return Domain.model_validate(body)

    async def list_domains(self, *, page_size: int = _DEFAULT_PAGE_LIMIT) -> list[Domain]:
        """Auto-paginated list of every domain visible to the credential."""
        items = await self._paginate(
            domains_path(),
            expected_key="domains",
            page_size=page_size,
        )
        return [Domain.model_validate(d) for d in items]

    async def list_addresses(self, domain_name: str) -> list[Address]:
        """Auto-paginated list of domain-level addresses for one domain
        (bare list, no ``show_all_personal=yes``).

        Historical note (Phase 2-i): this method intentionally did NOT
        pass ``show_all_personal=yes`` because of a banked finding that
        the flag returned a mixed set of entity types (address records
        AND address-endpoint bindings) and the Pydantic parser
        (``extra="allow"``) silently coerced the bindings into the
        ``Address`` shape, producing corrupt rows.

        Phase 2-iv.2 (2026-05-18) empirically refuted that finding on
        abc/Viirtue: ``probe_show_all_field_shapes.py`` verified 8/8
        records under ``show_all_personal=yes`` share the identical
        17-field Address schema — no mixed entity types. See Section 1
        Q4 of the 2-iv.2 plan. A Section 6 pre-ship gate re-runs the
        probe against claude.com.mv to confirm cross-tenant uniformity.

        For the post-2-iv.2 full-inventory fetch (caller-id register,
        user-scope, device-scope addresses), use
        :meth:`list_addresses_all_personal`. This bare method is
        retained for diagnostic / Phase 2-i historical compatibility
        and may be useful when a caller specifically wants the domain-
        default-only slice.
        """
        items = await self._paginate(
            addresses_path(domain_name),
            expected_key="addresses",
        )
        return [Address.model_validate(item) for item in items]

    async def list_addresses_all_personal(self, domain_name: str) -> list[Address]:
        """Auto-paginated list with ``show_all_personal=yes``.

        Returns the full set of addresses across all scopes — domain,
        user-level, device-level (E911 overrides), and caller_id
        register. The bare ``/addresses`` endpoint (:meth:`list_addresses`)
        returns only the domain-default; this method returns everything.

        Empirically verified against abc/Viirtue
        (``probe_show_all_field_shapes.py``, 2026-05-18): 8/8 records
        share the uniform 17-field Address schema — no mixed
        entity-type bindings as the Phase 2-i banked concern at
        :meth:`list_addresses` predicted. Phase 2-iv.2 Section 6
        pre-ship gate re-runs the probe against claude.com.mv to
        confirm cross-tenant uniformity before commit.

        Scope (domain / user / device / caller_id) is NOT a property
        of the response; it is derived at the service layer from how
        each address is referenced. See
        ``preflight_address_reference`` + the derivation algorithm
        in ``services/preflight.py``.
        """
        items = await self._paginate(
            addresses_path(domain_name),
            expected_key="addresses",
            extra_params={"show_all_personal": "yes"},
        )
        return [Address.model_validate(item) for item in items]

    async def get_address(self, domain_name: str, address_id: str) -> Address:
        from app.engine.netsapiens.paths import address_path

        body = await self._request_json("GET", address_path(domain_name, address_id))
        if not isinstance(body, dict):
            raise NetSapiensInvalidResponse(
                f"GET {address_path(domain_name, address_id)} returned non-object body"
            )
        return Address.model_validate(body)

    # ----- Phase 2-ii: phone numbers, time frames, dial rules -------------

    async def list_phone_numbers(self, domain_name: str) -> list[PhoneNumber]:
        """Auto-paginated list of DIDs owned by the domain."""
        items = await self._paginate(
            phone_numbers_path(domain_name),
            expected_key="phonenumbers",
        )
        return [PhoneNumber.model_validate(item) for item in items]

    async def get_phone_number(self, domain_name: str, phonenumber: str) -> PhoneNumber:
        body = await self._request_json("GET", phone_number_detail_path(domain_name, phonenumber))
        if not isinstance(body, dict):
            raise NetSapiensInvalidResponse(
                f"GET {phone_number_detail_path(domain_name, phonenumber)} returned non-object body"
            )
        return PhoneNumber.model_validate(body)

    async def list_time_frames(self, domain_name: str) -> list[TimeFrame]:
        """Auto-paginated list of time-frame definitions.

        Returns a discriminated union: each entry is either a
        ``TimeFrameAlways`` (sparse, no nested data) or a
        ``TimeFrameDaysOfWeek`` (nested ``timeframe-days-of-week-array``).
        Dispatch is driven by the ``timeframe-type`` field, which both
        shapes carry on the list endpoint per real probe data.

        Phase 2-ii.5 dropped the N+1 detail fetch — the list endpoint
        is self-sufficient for both variants.
        """
        items = await self._paginate(
            time_frames_path(domain_name),
            expected_key="timeframes",
        )
        return [_TIME_FRAME_ADAPTER.validate_python(item) for item in items]

    async def list_dial_rules(self, domain_name: str) -> list[DialRule]:
        """Auto-paginated list of dial rules in the domain's in-domain dial plan."""
        items = await self._paginate(
            dial_rules_path(domain_name),
            expected_key="dialrules",
        )
        return [DialRule.model_validate(item) for item in items]

    # ----- Phase 2-iii: users, answer rules, AAs, queues, agents ---------

    async def list_users(self, domain_name: str) -> list[User]:
        """Auto-paginated list of users (master inventory across all
        service-code variants). The list endpoint returns the same fields
        as the detail endpoint MINUS ``recording-configuration``; service
        layer issues N+1 ``get_user`` per record to fetch compliance.
        """
        items = await self._paginate(
            users_path(domain_name),
            expected_key="users",
        )
        return [User.model_validate(item) for item in items]

    async def get_user(self, domain_name: str, ext: str) -> User:
        """Per-user detail fetch — required for ``recording-configuration``
        (Section 4 D1 — compliance-load-bearing).
        """
        body = await self._request_json("GET", user_detail_path(domain_name, ext))
        if not isinstance(body, dict):
            raise NetSapiensInvalidResponse(
                f"GET {user_detail_path(domain_name, ext)} returned non-object body"
            )
        return User.model_validate(body)

    async def update_user(self, domain_name: str, ext: str, changes: dict) -> User:
        """PUT editable user fields, then return the fresh record.

        NetInsights office-manager write path. ``changes`` is a dict of
        NetSapiens v2 field names (hyphenated aliases, e.g.
        ``name-first-name``) -> new value. We PUT the partial body, then
        re-GET the detail record so callers always see the platform's
        canonical post-write state (the PUT response shape is not
        guaranteed to echo the full object across platforms).
        """
        await self._request_json(
            "PUT",
            user_detail_path(domain_name, ext),
            json_body=changes,
        )
        return await self.get_user(domain_name, ext)

    async def list_user_answer_rules(
        self,
        domain_name: str,
        ext: str,
    ) -> list[AnswerRule]:
        """Per-user answer rules. Only called for ``classify_user`` ==
        ``"standard"`` per Section 3.4 capture chain.
        """
        items = await self._paginate(
            user_answer_rules_path(domain_name, ext),
            expected_key="answerrules",
        )
        return [AnswerRule.model_validate(item) for item in items]

    async def list_auto_attendants(self, domain_name: str) -> list[AutoAttendant]:
        """AA discovery (Section 4 D2 — menu-tree deferred to 2-iii.5).

        Returns 5-field discovery records: attendant-name, user,
        starting-prompt, read-path, timeframes. The recursive menu-tree
        at ``read-path`` is NOT fetched here.
        """
        items = await self._paginate(
            auto_attendants_path(domain_name),
            expected_key="autoattendants",
        )
        return [AutoAttendant.model_validate(item) for item in items]

    async def get_auto_attendant_detail(
        self,
        domain_name: str,
        user_ext: str,
        prompt_id: str,
    ) -> AutoAttendantDetail:
        """Phase 2-iii.5: fetch one AA menu-tree node per Section 1 D1.

        Single-record endpoint — no pagination. Uses the canonical URL
        derived from ``(user_ext, prompt_id)`` per D1; NEVER uses the
        discovery record's ``read_path`` (Viirtue-specific
        ``/attendants/...`` shape, non-callable as-is per probe Q4).

        Raises ``NetSapiensNotFound`` on 404 (consumed by the
        ``_walk`` algorithm's ``AA_MENU_NODE_NOT_FOUND`` soft-stop path
        per Section 1 D9 / R2-L7).
        """
        path = auto_attendant_detail_path(domain_name, user_ext, prompt_id)
        body = await self._request_json("GET", path)
        if not isinstance(body, dict):
            raise NetSapiensInvalidResponse(f"GET {path} returned non-object body")
        return AutoAttendantDetail.model_validate(body)

    async def list_call_queues(self, domain_name: str) -> list[CallQueue]:
        """Auto-paginated list of callqueues + parks. ``callqueue-dispatch-type``
        on each record distinguishes queue (``"Ring All"`` / etc.) from park
        (``"-"``).
        """
        items = await self._paginate(
            call_queues_path(domain_name),
            expected_key="callqueues",
        )
        return [CallQueue.model_validate(item) for item in items]

    async def get_call_queue(self, domain_name: str, ext: str) -> CallQueue:
        """Detail-endpoint fetch for ``recording-configuration`` (load-bearing).
        Service layer merges list + detail per HANDOFF.md "Multi-endpoint
        merge into one row."
        """
        body = await self._request_json("GET", call_queue_detail_path(domain_name, ext))
        if not isinstance(body, dict):
            raise NetSapiensInvalidResponse(
                f"GET {call_queue_detail_path(domain_name, ext)} returned non-object body"
            )
        return CallQueue.model_validate(body)

    async def update_call_queue(
        self, domain_name: str, ext: str, changes: dict
    ) -> CallQueue:
        """PUT editable call-queue fields, then return the fresh record.

        NetInsights office-manager write path. ``changes`` uses the
        NetSapiens v2 hyphenated field aliases (e.g. ``description``,
        ``callqueue-max-wait-timeout-minutes``). We PUT the partial body
        then re-GET the detail record for the canonical post-write state.
        """
        await self._request_json(
            "PUT",
            call_queue_detail_path(domain_name, ext),
            json_body=changes,
        )
        return await self.get_call_queue(domain_name, ext)

    async def list_agents(self, domain_name: str) -> list[CallQueueAgent]:
        """Bulk agents endpoint (Section 4 D3) — one call per domain
        regardless of queue count. Returns ``queue_list`` + ``queue_list_status``
        cross-queue summary fields not available on the per-queue endpoint.
        """
        items = await self._paginate(
            agents_path(domain_name),
            expected_key="agents",
        )
        return [CallQueueAgent.model_validate(item) for item in items]

    # ----- Phase 2-iv: phones, per-user devices ---------------------------

    async def list_phones(self, domain_name: str) -> list[Phone]:
        """Auto-paginated list of physical phones (master device inventory).

        No detail endpoint exists for /phones — list payload is canonical
        (Discipline 11). Decorated keys like
        ``device-provisioning-sip-uri-N-shared-line-enabled;...`` land in
        each record's raw bag via Pydantic ``extra="allow"`` (Discipline 17).
        """
        items = await self._paginate(
            phones_path(domain_name),
            expected_key="phones",
        )
        return [Phone.model_validate(item) for item in items]

    async def list_user_devices(
        self,
        domain_name: str,
        ext: str,
    ) -> list[UserDevice]:
        """Auto-paginated list of per-user SIP endpoints.

        Called only for users with classify_variant=='standard' per
        Section 1 D9 (TOD/AA/queue/park users return empty arrays,
        confirmed via probes 145+146). Service layer enforces the
        variant filter; this method itself is unconditional.
        """
        items = await self._paginate(
            user_devices_path(domain_name, ext),
            expected_key="devices",
        )
        return [UserDevice.model_validate(item) for item in items]

    # ----- NetInsights: call history (CDRs) --------------------------------

    async def list_cdrs(
        self,
        *,
        datetime_start: str,
        datetime_end: str,
        cdr_type: str | None = None,
        limit: int = 100,
    ) -> list[dict]:
        """Call Detail Records for a date range (RFC3339 UTC timestamps).

        ``datetime_start`` / ``datetime_end`` are required and formatted
        like ``"2023-11-27T13:00:00Z"``. ``cdr_type`` is an optional
        filter (Inbound | Outbound | On-net | Off-net | Missed |
        Received). Returns the raw list of CDR dicts — CDR field sets
        vary by platform, so no Pydantic model is imposed here.

        Uses the shared start/limit auto-paginator with the required
        datetime params carried as ``extra_params``. ``limit`` is
        clamped to the NetSapiens-documented 1-1000 range.
        """
        page_size = max(1, min(int(limit), 1000))
        extra: dict[str, Any] = {
            "datetime-start": datetime_start,
            "datetime-end": datetime_end,
        }
        if cdr_type:
            extra["type"] = cdr_type
        return await self._paginate(
            cdrs_path(),
            expected_key="cdrs",
            page_size=page_size,
            extra_params=extra,
        )

    # ----- internals -------------------------------------------------------

    async def _paginate(
        self,
        path: str,
        *,
        expected_key: str,
        page_size: int = _DEFAULT_PAGE_LIMIT,
        extra_params: dict[str, Any] | None = None,
    ) -> list[dict]:
        """Walk start/limit pages until a partial page is returned.

        Per NETSAPIENS_API_SPEC.md §3.2: ``start`` is a **0-indexed offset**
        (not a since-filter). Passing ``start=1`` (an off-by-one) silently
        skips the first row — the address-capture bug that surfaced this fix.

        Per §3.3: list responses can arrive in several envelope shapes. We
        accept three: bare array, entity-named wrapper
        (``{expected_key: [...]}``), and generic wrapper
        (``{data|items|results: [...]}``). The fifth shape (ID-keyed object
        map) is deferred until a real consumer needs it; bank in HANDOFF.

        ``extra_params`` lets endpoints add their own required query string
        when a flag is needed. No 2-i caller uses it after the
        ``show_all_personal=yes`` revert; retained for Phase 2-ii/iii/iv
        list methods that may have per-endpoint required params.
        """
        out: list[dict] = []
        start = 0  # spec §3.2: 0-indexed offset, NOT a since-filter
        while True:
            params: dict[str, Any] = {"start": start, "limit": page_size}
            if extra_params:
                params.update(extra_params)
            body = await self._request_json("GET", path, params=params)
            page = _extract_list(body, expected_key, path=path)
            out.extend(page)
            if len(page) < page_size:
                return out
            start += page_size

    async def _resolve_bearer(self) -> str:
        """Return the Bearer token for the credential's auth method.

        - ``oauth2_password_grant``: token cached + refreshed via
          ``get_access_token``. Refresh-or-password-grant happens on
          cache miss / expiry; the cached state lives on the instance
          so subsequent calls reuse it.
        - ``api_key``: the API key IS the bearer. We decrypt the
          secret payload every call (no in-memory cache — Acrobits-
          style keys are long-lived and the decrypt is cheap, but
          keeping it stateless avoids holding plaintext for the life
          of the client instance).

        Phase 4-MVP 2026-05-29: extended to api_key after a tenant set
        up an api_key-only credential and hit the "auth_method not
        supported" hard wall on the source-domains page.
        """
        if self._credential.auth_method == "api_key":
            payload = _decrypt_secret_payload(self._credential)
            try:
                key = payload.get("api_key", "")
                if not isinstance(key, str) or not key.strip():
                    raise NetSapiensAuthError(
                        "Credential auth_method=api_key but stored payload has "
                        "no usable 'api_key' value — re-create the credential.",
                        status_code=None,
                    )
                return key.strip()
            finally:
                del payload  # drop the plaintext reference
        # default branch — OAuth2 password grant
        token, self._token_state = await get_access_token(
            self._credential,
            self._token_state,
            transport=self._transport,
        )
        return token

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        _retry_count: int = 0,
    ) -> Any:
        """Make the HTTP call, normalize status codes, parse JSON.

        On 401: drop the cached token state and retry once with a fresh
        password grant. Persistent 401 → ``NetSapiensAuthError``.

        ``json_body`` (Phase 3-MVP): when supplied, sent as the request
        body — httpx JSON-serializes it and sets
        ``Content-Type: application/json``. Used by the migration
        writers for POST/PUT creates. When None, no body is sent
        (the Phase 2 read path).
        """
        await acquire(self._redis, self._host, self._rps, self._burst)
        token = await self._resolve_bearer()
        url = f"{self._base_origin}{path}"
        try:
            async with _make_client(self._timeout, self._transport) as client:
                resp = await client.request(
                    method,
                    url,
                    params=params,
                    json=json_body,
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Accept": "application/json",
                    },
                )
        except httpx.TimeoutException as exc:
            raise NetSapiensTimeout(f"{method} {url} timed out") from exc
        except httpx.HTTPError as exc:
            raise NetSapiensError(f"HTTP transport error on {method} {url}: {exc}") from exc

        if resp.status_code == 401:
            if _retry_count == 0 and self._credential.auth_method == "oauth2_password_grant":
                # Cached token may have been rotated server-side. Drop
                # the in-memory state and retry once — the next
                # get_access_token call will skip the refresh step (no
                # state) and do a fresh password grant.
                self._token_state = None
                return await self._request_json(
                    method,
                    path,
                    params=params,
                    json_body=json_body,
                    _retry_count=_retry_count + 1,
                )
            # api_key: nothing to refresh; the key is the bearer. A 401
            # means the key is invalid / revoked / out of scope. Fall
            # through to raise NetSapiensAuthError so the operator
            # surfaces the wrong-key state and rotates rather than the
            # client silently spinning on a dead credential.
            ns_code, ns_msg = _extract_ns_error(resp)
            raise NetSapiensAuthError(
                f"{method} {url} returned 401 after token refresh",
                status_code=401,
                netsapiens_code=ns_code,
                netsapiens_message=ns_msg,
            )
        if resp.status_code == 403:
            ns_code, ns_msg = _extract_ns_error(resp)
            raise NetSapiensAuthError(
                f"{method} {url} returned 403",
                status_code=403,
                netsapiens_code=ns_code,
                netsapiens_message=ns_msg,
            )
        if resp.status_code == 404:
            ns_code, ns_msg = _extract_ns_error(resp)
            raise NetSapiensNotFound(
                f"{method} {url} returned 404",
                status_code=404,
                netsapiens_code=ns_code,
                netsapiens_message=ns_msg,
            )
        if resp.status_code == 429:
            ns_code, ns_msg = _extract_ns_error(resp)
            raise NetSapiensRateLimit(
                f"{method} {url} returned 429",
                status_code=429,
                netsapiens_code=ns_code,
                netsapiens_message=ns_msg,
            )
        if resp.status_code >= 500:
            ns_code, ns_msg = _extract_ns_error(resp)
            raise NetSapiensServerError(
                f"{method} {url} returned {resp.status_code}",
                status_code=resp.status_code,
                netsapiens_code=ns_code,
                netsapiens_message=ns_msg,
            )
        if not resp.is_success:
            ns_code, ns_msg = _extract_ns_error(resp)
            raise NetSapiensError(
                f"{method} {url} returned {resp.status_code}",
                status_code=resp.status_code,
                netsapiens_code=ns_code,
                netsapiens_message=ns_msg,
            )

        # Body-shape validation. A 2xx with a non-JSON body (a parked-domain
        # holding page, a misconfigured proxy) is treated as an invalid
        # response, not a transport-level error.
        ct_raw = resp.headers.get("content-type", "")
        ct_media = ct_raw.split(";", 1)[0].strip().lower()
        if ct_media != "application/json":
            raise NetSapiensInvalidResponse(
                f"{method} {url} returned unexpected content-type {ct_raw!r}",
                status_code=resp.status_code,
            )
        try:
            return resp.json()
        except json.JSONDecodeError as exc:
            raise NetSapiensInvalidResponse(
                f"{method} {url} returned 2xx but body was not JSON",
                status_code=resp.status_code,
            ) from exc


# Generic list-wrapper keys per NETSAPIENS_API_SPEC.md §3.3 — checked after
# the entity-named key. Ordered by frequency of appearance in the spec.
_GENERIC_WRAPPER_KEYS = ("data", "items", "results")


def _extract_list(body: Any, expected_key: str, *, path: str) -> list[dict]:
    """Pull the list payload out of a NetSapiens list-endpoint response.

    Handles three envelope shapes per spec §3.3:
      1. Bare array          ``[ {...}, {...} ]``
      2. Entity-named wrap   ``{ expected_key: [ {...} ] }``
      3. Generic wrap        ``{ "data"|"items"|"results": [ {...} ] }``

    The fifth spec shape (ID-keyed object map) is deferred until a real
    consumer needs it — see HANDOFF.md "ID-keyed envelope deferral."
    """
    if isinstance(body, list):
        return body
    if isinstance(body, dict):
        if expected_key in body and isinstance(body[expected_key], list):
            return body[expected_key]
        for key in _GENERIC_WRAPPER_KEYS:
            if key in body and isinstance(body[key], list):
                return body[key]
    raise NetSapiensInvalidResponse(
        f"GET {path} returned an unrecognized list envelope shape "
        f"(expected bare array, entity-named '{expected_key}' wrapper, or "
        f"generic data/items/results wrapper)"
    )


def _extract_ns_error(resp: httpx.Response) -> tuple[int | None, str | None]:
    """Best-effort parse of the {"code": N, "message": "..."} NetSapiens error body."""
    try:
        body = resp.json()
    except json.JSONDecodeError:
        return None, None
    if not isinstance(body, dict):
        return None, None
    code = body.get("code")
    msg = body.get("message")
    return (
        code if isinstance(code, int) else None,
        msg if isinstance(msg, str) else None,
    )
