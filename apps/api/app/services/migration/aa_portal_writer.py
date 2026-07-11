"""Auto-attendant menu writer via the CakePHP portal form endpoint.

The NetSapiens v2 REST API silently drops the ``auto-attendant`` menu
tier on both ``POST`` and ``PUT /autoattendants`` (confirmed live
across three payload shapes — see auto_attendant.py). The portal's
own "Attendant Designer" persists the tier through a CakePHP form
POST at ``/portal/attendants/edit``; this module replays that form.

Auth: a portal session is acquired once and its cookies are reused
for every AA in a migration run. The writer is gated entirely on
the destination ``PlatformCredential``'s ``portal_username`` +
encrypted ``portal_password`` fields (Phase 4-MVP 2026-06-01):

- Both set on the credential → ``from_credential`` returns a usable
  writer; the orchestrator runs the AA portal step.
- Either field unset → ``from_credential`` returns ``None`` and the
  orchestrator skips the portal step for that run.

There is no env-var fallback. Earlier revisions read
``ATLANTECH_PORTAL_PASSWORD`` as a fallback so the operator's own
tenant kept working without a config change; that turned out to be
too aggressive — it fired the writer on tenants (e.g. 50Tel) whose
destinations weren't even on the operator's MyVoip portal, and the
operator's creds bounced with confusing "expired" errors. Operators
now configure their destination credential's portal fields via the
Credentials page (``Portal auth`` button on the row).

``from_env`` is still exposed as a small backward-compat utility for
tests and ad-hoc scripts, but the orchestrator no longer calls it.

Portal base URL (2026-06-20 update): now derived from
``credential.base_url``. Earlier revisions hardcoded
``portal.uc.atlantech.net`` because at the time the v2 API host
(``login.my-voip.com``) was different from the portal host. Atlantech
has since consolidated both onto a single host per-credential — the
credential.base_url IS the portal host. The fallback default
``_DEFAULT_PORTAL_BASE`` is kept for ``from_env`` / tests; the
production ``from_credential`` path passes credential.base_url
explicitly so a tenant on e.g. ``core2-rkv`` or ``core1-phl``
works without code changes.

Scope endpoint (2026-06-20 DevTools capture, operator-confirmed):
The working scope-switch is
``GET /portal/domains/manage/{DOMAIN}/{URL_ENCODED_DESCRIPTION}``.
The older ``/portal/domains/edit/{DOMAIN}`` pattern this writer
historically used silently 302s to ``/portal/home`` without
establishing session scope; subsequent AA add POSTs then also bounce
to ``/portal/home``. The description is the destination domain's
friendly label as shown in the portal — we scrape
``GET /portal/domains`` for it.
"""

from __future__ import annotations

import contextlib
import os
import re

import httpx

from app.models.platform_credential import PlatformCredential
from app.services.credentials import (
    get_credential_portal_password,
    get_credential_portal_username,
)
from app.services.migration._warnings import emit_warning

_DEFAULT_PORTAL_BASE = "https://core1-rkv.uc.atlantech.net"
_PORTAL_USERNAME = "1000@MyVoip"  # default for env-var-fallback path
_PORTAL_PASSWORD_ENV = "ATLANTECH_PORTAL_PASSWORD"


def _extract_scope_cookies(set_cookie_header: str) -> dict[str, str]:
    """Pull domain-scope cookies (``NetsapiensPortal_*``) out of a raw
    Set-Cookie header, ignoring deletion sentinels.

    Live-surfaced 2026-06-02 on portal.uc.atlantech.net: the scope GET
    response Set-Cookie carries the domain-scope cookie but in a form
    httpx's RFC-compliant CookieJar parser silently rejects:

      NetsapiensPortal_1000MyVoip[sub_domain]=Q2FrZQ==.xyz;
        path=/; domain=; secure=1; HttpOnly=1; SameSite=Lax

    Three quirks at once: bracketed cookie name (``[sub_domain]``),
    ``secure=1/HttpOnly=1`` as key-value pairs instead of bare flags,
    and ``domain=`` with an empty value. Result: the cookie isn't
    accepted into the jar, the AA add POST goes out without domain
    scope, and the portal 302s to /portal/home.

    A Set-Cookie header may concatenate multiple cookies separated by
    commas (httpx joins multi-value headers that way). Split carefully
    — commas legitimately appear inside ``Expires=Thu, 01-Jan-...``
    date attributes — by only splitting before what looks like a cookie
    name (alphanumeric + brackets, followed by ``=``)."""
    if not set_cookie_header or set_cookie_header == "<none>":
        return {}
    result: dict[str, str] = {}
    parts = re.split(r",\s+(?=[A-Za-z_][\w\[\]]*=)", set_cookie_header)
    for part in parts:
        head = part.split(";", 1)[0]
        if "=" not in head:
            continue
        name, value = head.split("=", 1)
        name = name.strip()
        if not name.startswith("NetsapiensPortal_"):
            continue
        # Skip deletion cookies (deleted, or Expires in 1970).
        if value == "deleted" or "1970" in part:
            continue
        result[name] = value
    return result


def _build_cookie_header(jar, extra: dict[str, str]) -> str:
    """Manually serialize the Cookie header so we can include cookies
    httpx's RFC 6265 cookie serializer rejects.

    Live-surfaced 2026-06-02 on abcrefrigeration: Atlantech's portal
    scope cookie is named ``NetsapiensPortal_1000MyVoip[sub_domain]``.
    The brackets in the cookie name violate RFC 6265 (only token chars
    allowed), so when we pass cookies via the jar, httpx silently skips
    this cookie when building the Cookie header. The destination
    portal accepts the bracketed name fine in its OWN Set-Cookie
    response, but our outgoing Cookie header never carries it back.

    This helper sidesteps httpx's serializer: it walks the jar for the
    plain (non-bracketed) cookies AND appends each ``extra`` entry
    (parsed from Set-Cookie via ``_extract_scope_cookies``) regardless
    of name shape. Result: the AA POST carries both CAKEPHP and the
    NetsapiensPortal_* scope cookie, and Atlantech treats the request
    as domain-scoped."""
    parts: list[str] = []
    for cookie in jar:
        parts.append(f"{cookie.name}={cookie.value}")
    for name, value in extra.items():
        parts.append(f"{name}={value}")
    return "; ".join(parts)


def _dedupe_cakephp_cookies(jar) -> None:
    """After a portal scope GET, drop all but the newest CAKEPHP cookie.

    Live-surfaced 2026-06-02 on abcrefrigeration: Atlantech's portal
    scope GET (``/portal/domains/edit/{D}``) issues Set-Cookie with
    TWO directives — ``CAKEPHP=deleted; path=/portal`` (kill the old
    one) and ``CAKEPHP=<new>; path=/; domain=...`` (set a new one).
    Our login cookie was set at host-only ``path=/``, so httpx leaves
    that ORIGINAL CAKEPHP in the jar (the "delete /portal" directive
    doesn't match it) AND adds the new domain-explicit CAKEPHP.

    Now we have two CAKEPHP cookies that both match the next request
    URL. httpx serializes both into the Cookie header. Atlantech's
    server sees ambiguous CAKEPHP values and rejects with
    ``error=expired`` — the AA POST 302s to /portal/login.

    Defense: keep only the most-recently-set CAKEPHP (the one from
    the scope response). http.cookiejar doesn't track insertion order
    directly; use the latest ``expires`` timestamp as the discriminator,
    falling back to "domain-explicit beats host-only" since the new
    cookie always carries a Domain attribute."""
    cakes = [c for c in jar if c.name == "CAKEPHP"]
    if len(cakes) <= 1:
        return

    def _newness(cookie) -> tuple[int, int]:
        expires = cookie.expires or 0
        # When expires is the same (or both missing), prefer the
        # domain-explicit cookie — Atlantech's new scope cookie always
        # carries a Domain attribute.
        domain_score = 1 if cookie.domain else 0
        return (expires, domain_score)

    cakes.sort(key=_newness)
    for stale in cakes[:-1]:
        with contextlib.suppress(KeyError):
            jar.clear(stale.domain, stale.path, stale.name)


class _SessionExpiredError(Exception):
    """Raised internally when a portal response body is the
    unauthenticated login page HTML rather than the expected JSON or
    authenticated designer form. Triggers a re-login + single retry
    in the public write_aa_menu / create_aa_shell methods.

    Carries a ``diag`` dict so the wrapper can surface the full
    per-attempt diagnostic (cookies, location, scope state) if the
    retry also fails. Without this we lose visibility into whether the
    scope cookie was injected, what Location came back, etc."""

    def __init__(self, diag: dict | None = None) -> None:
        super().__init__("portal session expired")
        self.diag = diag or {}


def _looks_like_login_page(text: str) -> bool:
    """True when a 200 portal response body is the login form HTML.

    Live-surfaced 2026-06-01 on 4speedon50 Prompt_400001: the save
    endpoint returned 200 with the login page HTML (rather than the
    expected ``{"status":200,"message":"Saved N changes."}`` JSON) when
    the CakePHP session had expired mid-write. ``resp.status_code +
    resp.url.path`` checks miss this — the portal does NOT 302 to
    /portal/login on AJAX session expiry."""
    if "<!DOCTYPE html>" not in text:
        return False
    head = text[:600]
    return "/portal/login" in text or "Login" in head or "username" in head.lower()


# Surfaced in the migration report when the portal writer is
# unconfigured — the AA shell + audio still migrate, but the keypad
# menu does not, and that needs a clear manual follow-up.
PORTAL_UNCONFIGURED_WARNING = (
    "auto_attendant: menu tier NOT written — the destination credential has no "
    "portal_username / portal_password set. MANUAL ACTION: set the portal scraper "
    "auth via the Credentials page ('Portal auth' button on the destination "
    "credential row) and re-run the migration, or configure the AA keypad options "
    "by hand in the destination portal's Attendant Designer."
)

# Source ``option-N`` key → portal DTMF digit token.
_OPTION_TO_DIGIT = {
    "option-0": "0",
    "option-1": "1",
    "option-2": "2",
    "option-3": "3",
    "option-4": "4",
    "option-5": "5",
    "option-6": "6",
    "option-7": "7",
    "option-8": "8",
    "option-9": "9",
    "option-star": "star",
}
_ALL_DIGITS = ("1", "2", "3", "4", "5", "6", "7", "8", "9", "0", "star")


def _button_resp(destination_application: str | None) -> str:
    """Map a captured ``destination-application`` to the portal's
    ``button_resp`` value.

    The portal's internal app names don't always match the v2 API's
    ``destination-application`` enum. Captured live from the portal's
    own AA designer form (2026-05-26 probe on Atlantech myvoip):
    ``to-callqueue`` → ``sip:start@call-queuing`` (portal uses the
    short "call-queuing" form). The catch-all formerly emitted
    ``sip:start@to-callqueue``, which the portal 503s on.

    None input (live-surfaced 2026-05-27): an unconfigured AA option
    arrives at the writer with ``destination-application: None`` in
    the captured options dict (the capture's AA_OPTION_UNCONFIGURED
    branch preserves it losslessly). Returning empty signals
    "unassigned" to the portal; the caller already treats empty
    button_resp as the unassigned-digit case (see the ``else`` branch
    at the per-digit loop)."""
    if destination_application is None:
        return ""
    explicit = {
        "to-user": "sip:start@to-user",
        "to-queue": "sip:start@to-queue",
        "to-callqueue": "sip:start@call-queuing",
        # External phone-number dialing on Atlantech AAs uses the
        # canonical "sip:start@to-connection" responder. NetSapiens
        # source-side variants (to-connection-no-timeout, to-conn-
        # add-header, etc.) all collapse to plain to-connection on
        # the dest — the dropdown doesn't include the variants, so
        # the portal silently drops the option if we send them
        # verbatim (operator-confirmed 2026-06-22 on 24-7fireprotection
        # AA 4000 option 9 dialing 12012500470).
        "to-connection": "sip:start@to-connection",
        "to-connection-no-timeout": "sip:start@to-connection",
    }
    if destination_application in explicit:
        return explicit[destination_application]
    if destination_application.startswith("sip:"):
        return destination_application
    # Defense: any other "to-connection*" variant also collapses
    # to plain to-connection (the dest's dialplan only recognizes
    # the canonical responder; the variants exist on the source
    # but lose their semantic suffix in transit).
    if destination_application.startswith("to-connection"):
        return "sip:start@to-connection"
    # Viirtue-style ``<domain_name>`` custom dial-plan references
    # (e.g. ``<24-7fireprotection.com_4001>``) reference a
    # source-side custom dial plan by name. The destination has no
    # equivalent (rename + dial-plan re-create not supported), so
    # collapse to plain to-connection — the AA option's
    # ``destination-user`` is already the phone number the custom
    # dial plan would have dialed in the common case. Live-surfaced
    # 2026-06-22 on 24-7fireprotection AA 4001 option 1.
    if destination_application.startswith("<") and destination_application.endswith(">"):
        return "sip:start@to-connection"
    return f"sip:start@{destination_application}"


def _harvest_application_fields(form_html: str) -> dict[str, str]:
    """Pull the portal-generated ``application_*`` scaffolding fields
    from a designer form page.

    The save endpoint counts a button as a real change only when these
    per-digit hidden fields (directory/message/conference/repeat prompt
    ordinals) accompany it — a button-only payload reports
    "Saved N changes" but persists nothing. The ordinals are
    portal-assigned per AA, so they must be read from the live form
    rather than guessed."""
    fields: dict[str, str] = {}
    for tag in re.findall(r"<input\b[^>]*>", form_html, re.I):
        name = re.search(r'\bname=["\'](data\[Attendant\]\[application_[^"\']+\])["\']', tag)
        if not name:
            continue
        value = re.search(r'\bvalue=["\']([^"\']*)["\']', tag)
        fields[name.group(1)] = value.group(1) if value else ""
    return fields


def _harvest_button_resps(form_html: str) -> dict[str, str]:
    """Map DTMF digit token → ``button_resp`` value from a designer
    form. Used for post-save verification: a non-empty response on an
    assigned digit means the keypad option actually persisted."""
    resps: dict[str, str] = {}
    for tag in re.findall(r"<input\b[^>]*>", form_html, re.I):
        name = re.search(r'\bname=["\']data\[Attendant\]\[button_resp_1_([0-9]|star)\]["\']', tag)
        if not name:
            continue
        value = re.search(r'\bvalue=["\']([^"\']*)["\']', tag)
        resps[name.group(1)] = value.group(1) if value else ""
    return resps


class AtlantechPortalAAWriter:
    """Writes AA menu tiers via the Atlantech portal form endpoint.

    A single instance is created per migration run and its portal
    session is reused across every auto attendant.
    """

    def __init__(
        self,
        *,
        username: str,
        password: str,
        portal_base_url: str = _DEFAULT_PORTAL_BASE,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._username = username
        self._password = password
        self._portal_base = portal_base_url.rstrip("/")
        # Tests inject an httpx.MockTransport here; None → real network.
        self._transport = transport
        self._session_cookies: dict[str, str] | None = None

    @classmethod
    def from_env(cls) -> AtlantechPortalAAWriter | None:
        """Build the writer from ``ATLANTECH_PORTAL_PASSWORD``.

        Returns ``None`` when the variable is unset — the caller then
        skips the portal menu write (the AA is still created as a
        shell with audio, the menu tier just isn't populated)."""
        password = os.environ.get(_PORTAL_PASSWORD_ENV)
        if not password:
            return None
        return cls(username=_PORTAL_USERNAME, password=password)

    @classmethod
    def from_credential(cls, credential: PlatformCredential) -> AtlantechPortalAAWriter | None:
        """Build the writer from a destination ``PlatformCredential``.

        Reads ``portal_username`` + the decrypted ``portal_password``
        from the credential row. Returns ``None`` when either portal
        field is unset (the caller then skips the portal menu write
        entirely).

        Portal base URL is derived from ``credential.base_url`` —
        Atlantech consolidated the v2 API host and the portal host
        onto the same per-credential URL (e.g.,
        ``https://core1-rkv.uc.atlantech.net``). When a credential
        moves between Atlantech cores, the operator just updates
        base_url via the credential edit UI and this writer follows.
        """
        username = get_credential_portal_username(credential)
        if not username:
            return None
        password = get_credential_portal_password(credential)
        if not password:
            return None
        return cls(
            username=username,
            password=password,
            portal_base_url=credential.base_url,
        )

    async def _scrape_domain_description(
        self, client: httpx.AsyncClient, destination_domain: str
    ) -> str | None:
        """GET /portal/domains and pull the URL-encoded friendly
        description for ``destination_domain`` out of the page HTML.

        The listing page renders one ``<a>`` per domain whose href
        matches ``/portal/domains/manage/{DOMAIN}/{URL_ENCODED_DESCRIPTION}``.
        We use that href verbatim as the scope-switch URL — the
        description is already in the form Atlantech expects (spaces
        as ``+``, special chars URL-encoded).

        Returns the URL-encoded description (e.g.,
        ``Farm+Bureau+Insurance+-+Chris+Maye``) or None when the
        target domain isn't present in the listing — caller falls
        back to a plain ``/portal/domains/manage/{D}`` URL which the
        portal may or may not honor.
        """
        resp = await client.get(f"{self._portal_base}/portal/domains")
        if resp.status_code != 200:
            return None
        pattern = r"/portal/domains/manage/" + re.escape(destination_domain) + r"/([^\"'\s<>]+)"
        match = re.search(pattern, resp.text)
        return match.group(1) if match else None

    async def _ensure_session(self) -> dict[str, str]:
        """Log in to the portal and cache the session cookies."""
        if self._session_cookies is not None:
            return self._session_cookies

        async with httpx.AsyncClient(
            timeout=30.0, follow_redirects=True, transport=self._transport
        ) as client:
            # GET the login page first to seed the CAKEPHP session cookie.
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
        # A failed login redirects back under /portal/login; success
        # lands on the authenticated dashboard (/portal/home).
        # Include the resolved URL + the cookie-name set so a silent
        # cross-host SSO redirect (e.g., login.my-voip.com SSO'd onto
        # portal.uc.atlantech.net) is visible in the failure message
        # rather than getting masked as a generic "expired" further on.
        if "/portal/login" in resp.url.path:
            raise RuntimeError(
                f"Portal login failed — base={self._portal_base} username={self._username} "
                f"final_url={resp.url} status={resp.status_code} cookies={sorted(cookies)}"
            )
        self._session_cookies = cookies
        return cookies

    async def create_aa_shell(
        self,
        *,
        destination_domain: str,
        aa_user: str,
        attendant_name: str,
        time_frame: str = "default (all the time)",
    ) -> str:
        """POST the AA shell create to the portal's
        ``/portal/attendants/add``.

        Wraps ``_create_aa_shell_inner`` with one re-auth + retry on
        a session expiry (302 Location pointing back at /portal/login).
        Surfaces both attempts' diagnostic context on final failure so
        we can see WHY the retry also failed (scope cookie missing? cookie
        injected but Location still /portal/login? etc.)."""
        attempts: list[dict] = []
        for attempt in (1, 2):
            try:
                return await self._create_aa_shell_inner(
                    destination_domain=destination_domain,
                    aa_user=aa_user,
                    attendant_name=attendant_name,
                    time_frame=time_frame,
                )
            except _SessionExpiredError as exc:
                attempts.append({"attempt": attempt, **exc.diag})
                if attempt == 2:
                    raise RuntimeError(
                        f"Portal AA add for {aa_user}@{destination_domain}: session "
                        f"expired both attempts. attempt_1={attempts[0]} | "
                        f"attempt_2={attempts[1]}"
                    ) from None
                self._session_cookies = None

    async def _create_aa_shell_inner(
        self,
        *,
        destination_domain: str,
        aa_user: str,
        attendant_name: str,
        time_frame: str = "default (all the time)",
    ) -> str:
        """With ``createuser=1`` the portal creates BOTH the backing user
        AND the AA shell in a single call AND populates the portal-side
        menu-node defaults (per-digit application_* ordinals) that make
        the AA Designer-editable. The v2 API's two-step create (POST
        /users + POST /autoattendants) skips those defaults, leaving
        the AA shell unrenderable in the portal — live-surfaced on
        Atlantech myvoip 2026-05-25 (HANDOFF: AA shell from v2 API is
        portal-incompatible).

        Returns the portal-assigned ``Prompt_NNN`` id parsed from the
        302 ``Location`` header.

        ``time_frame`` defaults to ``"default (all the time)"`` — the
        portal's label for the always-on default timeframe. Custom
        timeframes require the source label-mapping (banked follow-up;
        most migrated AAs use the default)."""
        cookies = await self._ensure_session()

        async with httpx.AsyncClient(
            timeout=30.0,
            follow_redirects=False,
            cookies=cookies,
            transport=self._transport,
        ) as client:
            # Reseller sessions are domain-agnostic — scope to the
            # destination domain first (without this /portal/attendants/add
            # bounces back to /portal/home).
            #
            # 2026-06-20 DevTools capture (operator-confirmed against
            # core1-rkv.uc.atlantech.net): the working scope-switch is
            # GET /portal/domains/manage/{DOMAIN}/{URL_ENCODED_DESCRIPTION}.
            # The older /portal/domains/edit/{DOMAIN} pattern (used by
            # this writer historically) silently 302s to /portal/home
            # without establishing scope, then attendants/add also
            # bounces to /portal/home. The /manage/ endpoint sets the
            # server-side session domain (visible as the rotated
            # CAKEPHP cookie in the 302 response).
            #
            # The description is the destination domain's friendly
            # label as Atlantech shows it in the /portal/domains
            # listing (e.g., "Farm Bureau Insurance - Chris Maye"
            # URL-encoded to "Farm+Bureau+Insurance+-+Chris+Maye").
            # Scrape the listing page to extract it verbatim.
            description = await self._scrape_domain_description(client, destination_domain)
            if description:
                scope_url = (
                    f"{self._portal_base}/portal/domains/manage/{destination_domain}/{description}"
                )
            else:
                # Fallback if scrape didn't find the row (different
                # markup, paginated listing, permission filter, etc.):
                # try the /manage/{D} URL without a description suffix.
                # Atlantech may or may not honor it; if not, the
                # post-POST diagnostic will tell us.
                scope_url = f"{self._portal_base}/portal/domains/manage/{destination_domain}"
            scope_resp = await client.get(scope_url)
            scope_set_cookie = scope_resp.headers.get("set-cookie", "<none>")
            extra_scope = _extract_scope_cookies(scope_set_cookie)
            # Atlantech rotates the CAKEPHP cookie during scope GET;
            # drop the stale login cookie before the POST so we send
            # only the freshly-issued session. See helper docstring.
            _dedupe_cakephp_cookies(client.cookies.jar)
            add_url = f"{self._portal_base}/portal/attendants/add"
            # Build the Cookie header manually so we can include the
            # NetsapiensPortal_*[sub_domain] scope cookie (httpx's
            # RFC 6265 cookie serializer rejects bracketed names, so
            # the scope cookie never makes it onto the wire if we let
            # httpx build the Cookie header from the jar). Without
            # this header the POST is authenticated but NOT domain-
            # scoped, and Atlantech bounces to /portal/home.
            manual_cookie = _build_cookie_header(client.cookies.jar, extra_scope)
            resp = await client.post(
                add_url,
                data={
                    "_method": "POST",
                    "data[Attendant][starting]": "new",
                    "data[Attendant][start_action]": "new",
                    "data[Attendant][name_changed]": "1",
                    "data[Attendant][name]": attendant_name,
                    # createuser=1 → portal creates the backing user too.
                    "data[Attendant][createuser]": "1",
                    "data[Attendant][extension]": aa_user,
                    "data[Attendant][time_frame]": time_frame,
                    "data[Attendant][intro_enabled]": "0",
                },
                headers={
                    "Referer": f"{self._portal_base}/portal/attendants",
                    "Cookie": manual_cookie,
                },
            )
            # Capture the Cookie header ACTUALLY put on the wire by
            # httpx, so we can tell whether our manual header survived
            # or whether httpx silently overwrote it with the jar's
            # version (which omits the bracketed NetsapiensPortal_*
            # scope cookie).
            sent_cookie_header = resp.request.headers.get("cookie", "<missing>")
            # Diagnostic: iterate the underlying CookieJar directly
            # (dict-style access raises CookieConflict on duplicate
            # names). Surfaces the scope cookie as a NetsapiensPortal_*
            # entry IF the portal returned one in Set-Cookie.
            post_scope_cookies = sorted(
                f"{c.name}@{c.domain or '-'}{c.path or '-'}" for c in client.cookies.jar
            )
            injected_scope = sorted(extra_scope)

        if resp.status_code != 302:
            raise RuntimeError(
                f"Portal AA add failed for {aa_user}@{destination_domain}: "
                f"expected 302 redirect, got status={resp.status_code} "
                f"add_url={add_url} scope_url={scope_url} "
                f"scope_status={scope_resp.status_code} "
                f"scope_set_cookie={scope_set_cookie[:200]!r} "
                f"injected_scope={injected_scope} "
                f"post_scope_cookies={post_scope_cookies} "
                f"body={resp.text[:200]}"
            )

        location = resp.headers.get("location", "")
        # Session-expiry mid-write: the 302 points back at /portal/login
        # (with ?error=expired). The outer create_aa_shell wrapper
        # catches _SessionExpiredError, drops cookies, and retries once.
        # Pass full diagnostic so a double-failure surfaces what we saw
        # on each attempt (scope cookie status, login_cookies, etc.)
        # instead of a generic "session expired" message.
        if "/portal/login" in location:
            raise _SessionExpiredError(
                {
                    "location": location,
                    "scope_status": scope_resp.status_code,
                    "scope_set_cookie": scope_set_cookie[:200],
                    "injected_scope": injected_scope,
                    "login_cookies": sorted(cookies),
                    "post_scope_cookies": post_scope_cookies,
                    "response_body_head": resp.text[:200],
                }
            )
        # Location is /portal/attendants/edit/{ext}@{domain}/Prompt_NNN —
        # the portal-assigned prompt id is the suffix.
        match = re.search(r"/Prompt_(\d+)", location)
        if not match:
            raise RuntimeError(
                f"Portal AA add for {aa_user}@{destination_domain} returned "
                f"302 but Location had no Prompt_NNN suffix: {location!r} "
                f"(add_url={add_url} scope_url={scope_url} "
                f"scope_status={scope_resp.status_code} "
                f"scope_set_cookie={scope_set_cookie[:200]!r} "
                f"injected_scope={injected_scope} "
                f"login_cookies={sorted(cookies)} "
                f"post_scope_cookies={post_scope_cookies} "
                f"manual_cookie_built={manual_cookie[:300]!r} "
                f"sent_cookie_on_wire={sent_cookie_header[:300]!r})"
            )
        return f"Prompt_{match.group(1)}"

    async def write_aa_menu(
        self,
        *,
        destination_domain: str,
        aa_user: str,
        dest_prompt_id: str,
        prompt_ordinal: int,
        attendant_name: str,
        options: dict,
    ) -> str:
        """POST the AA menu tier to the portal edit endpoint.

        Wraps ``_write_aa_menu_inner`` with one re-auth + retry on a
        mid-write CakePHP session expiry (200 + login-page HTML body —
        see ``_looks_like_login_page``)."""
        attempts_diag: list[dict] = []
        for attempt in (1, 2):
            try:
                return await self._write_aa_menu_inner(
                    destination_domain=destination_domain,
                    aa_user=aa_user,
                    dest_prompt_id=dest_prompt_id,
                    prompt_ordinal=prompt_ordinal,
                    attendant_name=attendant_name,
                    options=options,
                )
            except _SessionExpiredError as exc:
                attempts_diag.append({"attempt": attempt, **exc.diag})
                if attempt == 2:
                    raise RuntimeError(
                        f"Portal AA menu for {dest_prompt_id}: session expired "
                        f"both attempts. attempt_1={attempts_diag[0]} | "
                        f"attempt_2={attempts_diag[1]}"
                    ) from None
                # Force fresh login on the next iteration.
                self._session_cookies = None

    async def _write_aa_menu_inner(
        self,
        *,
        destination_domain: str,
        aa_user: str,
        dest_prompt_id: str,
        prompt_ordinal: int,
        attendant_name: str,
        options: dict,
    ) -> str:
        """``options`` is the captured menu node's ``options`` dict
        (``option-N`` → ``{destination-user, destination-application,
        description}``). Every digit (assigned or empty) is sent with
        ``button_changed=1`` — the portal treats that field as
        "modified this session", not "assigned". Empty digits carry
        the ``[*]`` sentinel in ``button_from_name``.

        After the save, re-reads the designer form and raises if any
        assigned digit did not persist. Returns the raw save response.
        """
        cookies = await self._ensure_session()
        designer_url = (
            f"{self._portal_base}/portal/attendants/edit/"
            f"{aa_user}@{destination_domain}/{dest_prompt_id}"
        )
        digit_for = {digit: key for key, digit in _OPTION_TO_DIGIT.items()}

        assigned_digits: list[str] = []

        async with httpx.AsyncClient(
            timeout=30.0, follow_redirects=True, cookies=cookies, transport=self._transport
        ) as client:
            # Scope to the destination domain — same /portal/domains/manage
            # endpoint as create_aa_shell (see that method's comment for
            # the 2026-06-20 DevTools-capture finding).
            description = await self._scrape_domain_description(client, destination_domain)
            if description:
                scope_url = (
                    f"{self._portal_base}/portal/domains/manage/{destination_domain}/{description}"
                )
            else:
                scope_url = f"{self._portal_base}/portal/domains/manage/{destination_domain}"
            scope_resp = await client.get(scope_url)
            extra_scope = _extract_scope_cookies(scope_resp.headers.get("set-cookie", ""))
            # Drop stale CAKEPHP after scope GET (see helper docstring).
            _dedupe_cakephp_cookies(client.cookies.jar)
            # Harvest the portal-assigned application_* ordinals from the
            # live designer form. A button-only payload reports
            # "Saved N changes" but persists nothing — the save needs
            # these per-digit hidden fields alongside the buttons.
            form = await client.get(designer_url, headers={"X-Requested-With": "XMLHttpRequest"})
            app_fields = _harvest_application_fields(form.text)

            payload: dict[str, str] = {
                "_method": "POST",
                "data[Attendant][starting]": dest_prompt_id,
                "data[Attendant][start_action]": "new",
                "data[Attendant][name_changed]": "0",
                "data[Attendant][name]": attendant_name,
                "data[Attendant][intro_enabled_changed]": "0",
                "data[Attendant][intro_enabled]": "0",
                "data[Attendant][tier_1_active_page]": "empty",
                "data[Attendant][tier_2_active_page]": "empty",
                "data[Attendant][attendant_tier_1_1_hiddenvalue]": str(prompt_ordinal),
                "data[Attendant][tier_1_prompt]": str(prompt_ordinal),
                "data[Attendant][options_changed_1]": "0",
                "data[Attendant][options_base]": "/portal/attendants/options/",
                "data[Attendant][options_user_dial_1]": "0",
                "data[Attendant][options_user_timeout_1]": "Repeat the greeting prompt",
                "data[Attendant][options_user_unkown_1]": "Repeat the greeting prompt",
                "data[Attendant][options_UserDtmfT1_1]": "-1",
                "data[Attendant][options_UserDtmfTL_1]": "-1",
                "data[Attendant][options_UserDtmfCnt_1]": "-1",
            }
            payload.update(app_fields)

            nested_tier_digits: list[str] = []
            for digit in _ALL_DIGITS:
                opt = options.get(digit_for[digit]) or {}
                # Nested-AA tier detection: when the option has an
                # inline ``auto-attendant`` subkey AND
                # destination-application is None, the source defined
                # this digit as a sub-menu (multi-tier AA), not as a
                # direct dial. Our writer only persists single-tier
                # menus — there's no portal endpoint we replay for a
                # nested tier. Leave the digit unassigned and record
                # the digit for a post-loop MANUAL ACTION warning so
                # the operator knows to configure the sub-menu by hand
                # in the Atlantech AA Designer. Live-surfaced 2026-06-23
                # on 24-7fireprotection AA 4002 option 2 ("tier More
                # options" routing to a 5-option sub-menu).
                if (
                    opt
                    and opt.get("destination-application") is None
                    and isinstance(opt.get("auto-attendant"), dict)
                ):
                    nested_tier_digits.append(digit)
                    resp_val = ""
                    dest_user = ""
                    title = "Choose Application"
                    from_name = "[*]"
                elif opt:
                    assigned_digits.append(digit)
                    resp_val = _button_resp(opt.get("destination-application", "to-user"))
                    dest_user = opt.get("destination-user") or ""
                    title = opt.get("description", "")
                    from_name = ""
                else:
                    # Empty digit — "[*]" in button_from_name is the
                    # portal's "unassigned" sentinel.
                    resp_val = ""
                    dest_user = ""
                    title = "Choose Application"
                    from_name = "[*]"
                payload[f"data[Attendant][button_resp_1_{digit}]"] = resp_val
                payload[f"data[Attendant][button_dest_1_{digit}]"] = dest_user
                payload[f"data[Attendant][button_title_1_{digit}]"] = title
                payload[f"data[Attendant][button_from_name_1_{digit}]"] = from_name
                payload[f"data[Attendant][button_keywords_1_{digit}]"] = ""
                # button_changed = "modified this session" — mark every digit.
                payload[f"data[Attendant][button_changed_1_{digit}]"] = "1"

            if nested_tier_digits:
                # Source defined these digits as sub-menu tiers (nested
                # AA). We left them unassigned on the destination form
                # because the writer only persists single-tier menus.
                # Operator configures the sub-menus by hand in the
                # Atlantech Designer.
                emit_warning(
                    f"auto_attendant {aa_user}/{dest_prompt_id}: digit(s) "
                    f"{nested_tier_digits} are nested AA tiers on the "
                    f"source (sub-menu options). MANUAL ACTION: open the "
                    f"AA in the destination Attendant Designer and "
                    f"configure these digits as multi-tier options by hand."
                )

            # The save endpoint is the bare /attendants/edit (returns a
            # JSON {"status","message"}); the form's own action URL just
            # re-renders the designer. Manual Cookie header so the
            # bracketed scope cookie reaches the server (see helper).
            resp = await client.post(
                f"{self._portal_base}/portal/attendants/edit",
                data=payload,
                headers={
                    "X-Requested-With": "XMLHttpRequest",
                    "Referer": designer_url,
                    "Cookie": _build_cookie_header(client.cookies.jar, extra_scope),
                },
            )
            if resp.status_code != 200 or "/portal/login" in resp.url.path:
                raise RuntimeError(
                    f"Portal AA edit failed for {dest_prompt_id}: "
                    f"status={resp.status_code} url={resp.url} body={resp.text[:200]}"
                )
            # Session-expiry mid-write: the save endpoint returns 200 +
            # login-page HTML rather than 302ing to /portal/login (so
            # the status/url checks above pass through). The outer
            # write_aa_menu wrapper catches _SessionExpiredError, drops
            # cookies, and retries once.
            if _looks_like_login_page(resp.text):
                raise _SessionExpiredError(
                    {
                        "stage": "save_post",
                        "save_status": resp.status_code,
                        "save_url": str(resp.url),
                        "save_body_head": resp.text[:200],
                        "injected_scope": sorted(extra_scope),
                    }
                )
            # The "Saved N changes" JSON is NOT proof the buttons stuck
            # (a misformed payload reports success and persists nothing).
            # Re-read the designer form and confirm each assigned digit
            # actually carries a routing response.
            verify = await client.get(designer_url, headers={"X-Requested-With": "XMLHttpRequest"})
            if _looks_like_login_page(verify.text):
                raise _SessionExpiredError(
                    {
                        "stage": "verify_get",
                        "save_status": resp.status_code,
                        "verify_status": verify.status_code,
                        "verify_body_head": verify.text[:200],
                        "injected_scope": sorted(extra_scope),
                    }
                )
        landed = _harvest_button_resps(verify.text)
        missing = sorted(d for d in assigned_digits if not landed.get(d))
        if missing:
            raise RuntimeError(
                f"Portal AA menu for {dest_prompt_id} did not persist — digit(s) "
                f"{missing} have no routing on re-read (portal said: {resp.text[:120]})"
            )
        return resp.text
