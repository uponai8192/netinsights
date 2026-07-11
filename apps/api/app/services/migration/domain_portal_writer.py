"""Domain config writer via the v2 REST API as the portal reseller-admin.

Atlantech's reseller policy locks several v2 REST API domain fields
(caller-id-name, caller-id-number, caller-id-number-emergency,
area-code, emergency-address-id, voicemail-transcription, core-server)
when called with the destination credential's OAuth token (presumably
a restricted API user). The portal user 1000@MyVoip is the
reseller ADMIN — its JWT bypasses the same locks because admins can
override their own policy.

This module:
1. Logs into the portal via the same form POST as aa_portal_writer
   (portal_username / portal_password on the destination credential).
2. Scrapes the portal's ``ns_t`` JWT from the post-login page HTML
   (the portal stores it via ``localStorage.setItem('ns_t', "<jwt>")``
   for its own /ns-api/v2/ calls).
3. PUTs the locked fields to /ns-api/v2/domains/{D} using that JWT
   as Authorization: Bearer, with the source fields in their v2
   dashed form + synchronous=yes.

Discovery via DevTools capture 2026-06-02. Earlier paths attempted +
retired: form scrape via /portal/domains/edit/{D} (3c9f97d/03b3fc1/
ae7d961 — 302's to login on fresh session), v1 /ns-api/ with CAKEPHP
cookie + inline user/pwd (4e7b19e/a62d1ad — 400 empty body, wrong
auth shape).
"""

from __future__ import annotations

import os
import re

import httpx

from app.models.platform_credential import PlatformCredential
from app.services.credentials import (
    get_credential_portal_password,
    get_credential_portal_username,
)
from app.services.migration.aa_portal_writer import AtlantechPortalAAWriter

_JWT_FROM_LOGIN_RE = re.compile(
    r"localStorage\.setItem\(\s*['\"]ns_t['\"]\s*,\s*['\"]([^'\"]+)['\"]\s*\)"
)


def _extract_portal_jwt(html: str) -> str | None:
    """Pull the ``ns_t`` JWT out of a portal page's inline script.

    The portal injects ``localStorage.setItem('ns_t', "<jwt>")`` on
    every authenticated page render — that JWT is the bearer token
    the portal's own JS uses for /ns-api/v2/ calls. Capturing it from
    the login response (or any subsequent authenticated page) lets us
    call the v2 API as the portal user, whose reseller-admin scope
    bypasses the per-domain policy locks that hit our destination
    credential's OAuth token."""
    m = _JWT_FROM_LOGIN_RE.search(html)
    return m.group(1) if m else None


_DEFAULT_PORTAL_BASE = "https://core1-rkv.uc.atlantech.net"
_PORTAL_PASSWORD_ENV = "ATLANTECH_PORTAL_PASSWORD"


class PortalDomainWriteError(Exception):
    """Raised when the portal domain-edit save did not return a JSON
    success response, or when the session evaporated mid-write. The
    caller treats this as non-fatal — emits a MANUAL ACTION warning
    and the operator sets the fields by hand."""


class AtlantechPortalDomainWriter:
    """Writes reseller-locked domain config fields via the portal form.

    A single instance is created per migration run; session is reused
    across every domain write.
    """

    def __init__(
        self,
        *,
        username: str,
        password: str,
        portal_base_url: str = _DEFAULT_PORTAL_BASE,
        transport: httpx.AsyncBaseTransport | None = None,
        share_session_from: AtlantechPortalAAWriter | None = None,
    ) -> None:
        self._username = username
        self._password = password
        self._portal_base = portal_base_url.rstrip("/")
        self._transport = transport
        self._session_cookies: dict[str, str] | None = None
        # JWT bearer token from the portal login response (the portal's
        # JS stores it under localStorage.ns_t for its own /ns-api/v2/
        # calls). Captured by _ensure_session via _extract_portal_jwt.
        # Used as Authorization: Bearer on the v2 API recovery call —
        # carries the portal user's reseller-admin scope, which
        # bypasses the per-domain policy locks that hit our
        # destination credential's OAuth token.
        self._portal_jwt: str | None = None
        self._share_session_from = share_session_from

    @classmethod
    def from_credential(
        cls,
        credential: PlatformCredential,
        *,
        share_session_from: AtlantechPortalAAWriter | None = None,
    ) -> AtlantechPortalDomainWriter | None:
        """Build from a destination ``PlatformCredential``. Returns
        ``None`` when portal scraper auth is unset on the credential —
        caller then skips the portal write and the operator gets a
        MANUAL ACTION warning instead.

        ``share_session_from`` reuses the supplied AA writer's session
        (login + cookies) instead of opening a new one — see the
        constructor docstring."""
        username = get_credential_portal_username(credential)
        if not username:
            return None
        password = get_credential_portal_password(credential)
        if not password:
            return None
        # 2026-06-22: derive portal base from credential.base_url —
        # same fix as the AA portal writer (ef6c9df). Atlantech moved
        # from portal.uc.atlantech.net to core1-rkv.uc.atlantech.net;
        # the hardcoded old URL silently 404'd device-override PUTs
        # (operator-confirmed regression on 123medical 2026-06-22:
        # wui.http_enable stopped landing where it previously did).
        # base_url tracks per-credential, so future host moves just
        # require an Edit on the credential.
        return cls(
            username=username,
            password=password,
            portal_base_url=credential.base_url,
            share_session_from=share_session_from,
        )

    @classmethod
    def from_env(cls) -> AtlantechPortalDomainWriter | None:
        """Back-compat utility for tests / scripts. Reads
        ``ATLANTECH_PORTAL_PASSWORD`` env var."""
        password = os.environ.get(_PORTAL_PASSWORD_ENV)
        if not password:
            return None
        return cls(username="1000@MyVoip", password=password)

    async def _ensure_session(self) -> dict[str, str]:
        # Delegate to the shared AA writer if one was supplied (legacy
        # path; kept for future use). Note: this skips JWT extraction
        # because the shared writer doesn't capture it — the v2 PUT
        # fallback below will skip itself if no JWT is available, and
        # the writer will surface a clear "no JWT" warning rather than
        # silently failing.
        if self._share_session_from is not None:
            return await self._share_session_from._ensure_session()
        if self._session_cookies is not None:
            return self._session_cookies
        async with httpx.AsyncClient(
            timeout=30.0, follow_redirects=True, transport=self._transport
        ) as client:
            await client.get(f"{self._portal_base}/portal/login")
            resp = await client.post(
                f"{self._portal_base}/portal/login/login",
                data={
                    "_method": "POST",
                    "data[Login][vendor]": "",
                    "data[Login][id_token]": "",
                    "data[Login][username]": self._username,
                    "data[Login][password]": self._password,
                },
            )
            cookies = dict(client.cookies)
            # Pull the portal's JWT out of the post-login page (the
            # portal injects `localStorage.setItem('ns_t', "<jwt>")` on
            # authenticated renders). Login itself may not carry it if
            # the response is a redirect chain; fall back to a GET on
            # /portal/home which always carries the JWT for an
            # authenticated session.
            self._portal_jwt = _extract_portal_jwt(resp.text)
            if self._portal_jwt is None:
                home_resp = await client.get(f"{self._portal_base}/portal/home")
                self._portal_jwt = _extract_portal_jwt(home_resp.text)
        if "/portal/login" in resp.url.path:
            raise PortalDomainWriteError(
                f"Portal login failed — base={self._portal_base} "
                f"username={self._username} final_url={resp.url} "
                f"status={resp.status_code}"
            )
        self._session_cookies = cookies
        return cookies

    async def patch_domain_config(
        self,
        *,
        destination_domain: str,
        fields: dict[str, str | int | None],
        reseller: str | None = None,
    ) -> dict[str, object]:
        """Update reseller-locked domain fields by PUT'ing them to the
        v2 REST API as the PORTAL user (reseller-admin scope) rather
        than the destination credential's API user.

        Discovery (2026-06-02 DevTools capture on portal.uc.atlantech
        .net): the portal injects its v2 API bearer token into every
        authenticated page as ``localStorage.setItem('ns_t', "<jwt>")``.
        Decoded, that JWT has ``user_scope: Reseller`` — i.e. the
        portal user (1000@MyVoip) is a reseller admin. The destination
        credential's OAuth token (which the regular v2 PUT in
        ``_patch_domain_config`` uses) is most likely a more-restricted
        API user, which is why the reseller policy locks caller-id-* /
        area-code / etc. on its writes but presumably NOT on the
        reseller-admin's writes.

        Implementation: PUT /ns-api/v2/domains/{D} with the JWT as
        Bearer auth + the source fields in their v2 dashed form. Re-
        verify happens in the caller (domain.py re-reads via the v2
        API and recomputes drift).

        Returns a diagnostic dict (``v2_status``, ``v2_body_head``,
        ``mapped``, ``jwt_present``) for the caller's drift report.

        Earlier paths attempted: form scrape via /portal/domains/edit/
        {D} (3c9f97d/03b3fc1/ae7d961 — 302's to login), v1 /ns-api/
        with CAKEPHP cookie + inline user/pwd auth (4e7b19e/a62d1ad —
        400 empty body). Both retired; the JWT path is the one the
        portal itself uses.
        """
        await self._ensure_session()
        jwt = self._portal_jwt

        # Build the v2 PUT payload (dashed field names).
        sent: dict[str, object] = {}
        for source_key, source_value in fields.items():
            if source_value is None or source_value == "":
                continue
            sent[source_key] = source_value
        if not sent:
            return {
                "v2_status": None,
                "v2_body_head": "<no fields to send>",
                "mapped": [],
                "jwt_present": jwt is not None,
            }
        if jwt is None:
            return {
                "v2_status": None,
                "v2_body_head": (
                    "<no portal JWT captured from login response; cannot "
                    "authenticate v2 PUT as reseller admin>"
                ),
                "mapped": [],
                "jwt_present": False,
            }

        # 2026-06-22 operator-confirmed against core1-rkv:
        # - POST /ns-api/v2/domains (the old upsert format) now 409s
        #   with "Domain Already Exists" — the upsert behavior was
        #   removed when Atlantech moved hosts.
        # - PUT /ns-api/v2/domains/{D} is the right verb for updating
        #   an existing domain.
        # - Both endpoints now require a ``reseller`` body parameter
        #   (the operator's territory in the Atlantech portal, e.g.
        #   "My-VoIP"). Without it the API 400s with
        #   "Bad request. Missing parameter 'reseller'.".
        #
        # The reseller value comes from the destination credential
        # (PlatformCredential.reseller, set via the credential edit
        # UI). None = the writer skips passing the parameter (works
        # against platforms where the field isn't required).
        v2_url = f"{self._portal_base}/ns-api/v2/domains/{destination_domain}"
        body = dict(sent)
        if reseller:
            body["reseller"] = reseller

        async with httpx.AsyncClient(
            timeout=30.0,
            follow_redirects=False,
            transport=self._transport,
        ) as client:
            v2_resp = await client.put(
                v2_url,
                params={"synchronous": "yes"},
                json=body,
                headers={
                    "Authorization": f"Bearer {jwt}",
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                },
            )

        return {
            "v2_status": v2_resp.status_code,
            "v2_body_head": v2_resp.text[:300],
            "v2_url": v2_url,
            "mapped": sorted(sent),
            "jwt_present": True,
        }

    async def patch_device_config(
        self,
        *,
        destination_domain: str,
        user_ext: str,
        device_name: str,
        fields: dict[str, str | int | None],
        reseller: str | None = None,
    ) -> dict[str, object]:
        """Update reseller-locked device fields (notably
        ``device-provisioning-overrides``) via PUT as the portal
        reseller-admin.

        Same JWT-bypass pattern as ``patch_domain_config`` — the
        destination credential's OAuth token's PUT to the device
        detail endpoint either gets silently merged with the existing
        value or rejected entirely (live-surfaced 2026-06-03 on
        abcrefrigeration: device-provisioning-overrides sent our 2-
        line override but got back the device's pre-existing
        programablekey config). The reseller-admin JWT bypasses that.

        URL: PUT /ns-api/v2/domains/{D}/users/{U}/devices/{DEVICE}
        with ?synchronous=yes (forces 200 with persisted state
        instead of 202 Accepted)."""
        await self._ensure_session()
        jwt = self._portal_jwt

        sent: dict[str, object] = {}
        for k, v in fields.items():
            if v is None or v == "":
                continue
            sent[k] = v
        if not sent:
            return {
                "v2_status": None,
                "v2_body_head": "<no fields to send>",
                "mapped": [],
                "jwt_present": jwt is not None,
            }
        if jwt is None:
            return {
                "v2_status": None,
                "v2_body_head": "<no portal JWT captured>",
                "mapped": [],
                "jwt_present": False,
            }

        # Live diag iterations 2026-06-07:
        # - PUT /devices/{device}?synchronous=yes → 202 Accepted (queued
        #   async; the synchronous flag isn't honored on this endpoint).
        # - POST /devices (upsert attempt) → 409 "Device already exists"
        #   (strict create, not upsert like domains).
        # PUT is the right verb. The 202 means we just need to poll the
        # device GET in the caller until the update lands — see
        # _patch_device_config's poll loop after this returns.
        v2_url = (
            f"{self._portal_base}/ns-api/v2/domains/{destination_domain}"
            f"/users/{user_ext}/devices/{device_name}"
        )
        body = dict(sent)
        if reseller:
            body["reseller"] = reseller
        async with httpx.AsyncClient(
            timeout=30.0, follow_redirects=False, transport=self._transport
        ) as client:
            v2_resp = await client.put(
                v2_url,
                params={"synchronous": "yes"},
                json=body,
                headers={
                    "Authorization": f"Bearer {jwt}",
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                },
            )

        return {
            "v2_status": v2_resp.status_code,
            "v2_body_head": v2_resp.text[:300],
            "v2_url": v2_url,
            "mapped": sorted(sent),
            "jwt_present": True,
        }
