"""Device-provisioning-overrides writer via the legacy SiPbx
inventory portal form.

Discovered 2026-06-22 via operator DevTools capture: the v2 API
silently drops ``device-provisioning-overrides`` PUTs on BOTH
``core1-rkv.uc.atlantech.net`` (returns 202 + no persist) and the
older ``portal.uc.atlantech.net`` (same). The field is reseller-
locked at the v2 layer for our credential's user.

The Atlantech portal UI lets you edit it manually — the form sits
at ``POST /portal/inventory/edit/phone/{MAC}`` on
``portal.uc.atlantech.net`` (a CakePHP route on the LEGACY portal
host, NOT the modern core1-rkv portal). The form takes
``data[Phone][overrides]`` along with the rest of the phone's
configuration; submitting it 302s to /portal/inventory/index/phones
on success.

This writer replays that form. Auth: per-credential
``portal_username`` + ``portal_password`` (same as the AA writer).
Falls back to ``ATLANTECH_PORTAL_PASSWORD`` env var when the
credential's portal auth is unset — necessary because the operator's
reseller-admin login (1000@MyVoip) has cross-domain inventory
access where a per-tenant user may not.

URL pattern:
    GET /portal/inventory/edit/phone/{MAC}/{DOMAIN}?_=<ts>
        — returns the form HTML with current values
    POST /portal/inventory/edit/phone/{MAC}
        — saves; 302 to /portal/inventory/index/phones on success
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

# 2026-06-22: inventory endpoint lives on the LEGACY portal host
# (portal.uc.atlantech.net), NOT the modern core1-rkv host that the
# AA / domain portal writers use. Hardcoded because Atlantech is the
# only operator using portal-form scrapes; extend with a per-
# credential column when a second operator's portal needs it.
_INVENTORY_PORTAL_BASE = "https://portal.uc.atlantech.net"
_FALLBACK_USERNAME = "1000@MyVoip"  # operator's reseller-admin
_PORTAL_PASSWORD_ENV = "ATLANTECH_PORTAL_PASSWORD"


# Surfaced when the writer is unavailable but the device write detects
# overrides drift. Lets the operator know the manual portal-template
# fallback is the path forward for that run.
INVENTORY_UNCONFIGURED_WARNING = (
    "device-provisioning-overrides: inventory portal writer unconfigured — "
    "neither the destination credential has portal_username/portal_password "
    "set NOR is ATLANTECH_PORTAL_PASSWORD env var present. MANUAL ACTION: "
    "set the override at the device-template / domain-template level in the "
    "Atlantech portal so all devices inherit, OR configure the credential's "
    "Portal auth via the Credentials page and re-run."
)


def _parse_phone_form_fields(form_html: str) -> dict[str, str]:
    """Extract every ``data[Phone][...]`` form input value from the
    edit-phone form HTML returned by GET
    ``/portal/inventory/edit/phone/{MAC}/{DOMAIN}``.

    The portal's form contains ~25 fields (model, mac, mac_clean,
    resync, line1..16, notes, dir_inc, overrides). All must be
    echoed back on save — submitting only the changed field wipes
    everything else.

    The form HTML mixes ``<input name="data[Phone][X]" value="..."``
    and ``<select name="data[Phone][X]">`` with one option SELECTED.
    Captures both. Textareas (e.g. data[Phone][notes]) need a third
    pattern."""
    fields: dict[str, str] = {}

    # <input name="data[Phone][X]" ... value="Y">  (value attr is
    # optional → empty when absent, e.g. blank line2..16)
    for tag in re.findall(
        r"<input\b[^>]*\bname=[\"']data\[Phone\]\[[^\"']+\][\"'][^>]*>",
        form_html,
        re.I,
    ):
        name_match = re.search(r'\bname=["\'](data\[Phone\]\[[^"\']+\])["\']', tag)
        if not name_match:
            continue
        # Skip hidden/checkbox/radio type attributes if they're not
        # relevant. The portal's form only uses text + hidden +
        # checkbox; we treat them all as flat key-value.
        value_match = re.search(r'\bvalue=["\']([^"\']*)["\']', tag)
        fields[name_match.group(1)] = value_match.group(1) if value_match else ""

    # <select name="data[Phone][X]"> ... <OPTION VALUE="Y" SELECTED>
    for sel_block in re.findall(
        r'<select\b[^>]*\bname=["\']data\[Phone\]\[[^"\']+\]["\'][^>]*>.*?</select>',
        form_html,
        re.I | re.S,
    ):
        name_match = re.search(r'\bname=["\'](data\[Phone\]\[[^"\']+\])["\']', sel_block)
        if not name_match:
            continue
        # Pick the SELECTED option; if none, use the first option's value.
        selected = re.search(
            r'<option\b[^>]*\bvalue=["\']([^"\']*)["\'][^>]*\bselected\b',
            sel_block,
            re.I,
        )
        if selected:
            fields[name_match.group(1)] = selected.group(1)
        else:
            first = re.search(r'<option\b[^>]*\bvalue=["\']([^"\']*)["\']', sel_block, re.I)
            fields[name_match.group(1)] = first.group(1) if first else ""

    # <textarea name="data[Phone][X]">...content...</textarea>
    for tag in re.findall(
        r'<textarea\b[^>]*\bname=["\']data\[Phone\]\[[^"\']+\]["\'][^>]*>[^<]*</textarea>',
        form_html,
        re.I,
    ):
        name_match = re.search(r'\bname=["\'](data\[Phone\]\[[^"\']+\])["\']', tag)
        content_match = re.search(r">([^<]*)</textarea>", tag, re.I)
        if name_match:
            fields[name_match.group(1)] = content_match.group(1) if content_match else ""

    return fields


class InventoryPortalWriteError(Exception):
    """Raised when the inventory portal write can't proceed (login
    failed, form GET returned login page, save POST returned an
    unexpected response). Caller surfaces via emit_warning rather
    than bailing the migration."""


class AtlantechPortalInventoryWriter:
    """Edits device-provisioning-overrides via the legacy SiPbx
    portal's CakePHP form at /portal/inventory/edit/phone/{MAC}.

    One session per migration run; cookies cached between devices.
    """

    def __init__(
        self,
        *,
        username: str,
        password: str,
        portal_base_url: str = _INVENTORY_PORTAL_BASE,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._username = username
        self._password = password
        self._portal_base = portal_base_url.rstrip("/")
        self._transport = transport
        self._session_cookies: dict[str, str] | None = None

    @classmethod
    def from_credential(
        cls, credential: PlatformCredential | None
    ) -> AtlantechPortalInventoryWriter | None:
        """Build from the per-credential portal_username + portal_password
        when set; fall back to ATLANTECH_PORTAL_PASSWORD env var with
        the hardcoded operator-admin username.

        The legacy portal at portal.uc.atlantech.net requires a user
        with cross-domain inventory rights. The per-tenant
        portal_username (e.g. 3003@50tel) MAY work if the user is
        scoped widely enough; if not, env-var fallback to
        1000@MyVoip provides the operator's reseller-admin login.

        Returns ``None`` only when there is no usable auth at all
        (no credential portal_password AND no env var) — caller then
        emits INVENTORY_UNCONFIGURED_WARNING."""
        if credential is not None:
            username = get_credential_portal_username(credential)
            password = get_credential_portal_password(credential)
            if username and password:
                return cls(username=username, password=password)
        env_password = os.environ.get(_PORTAL_PASSWORD_ENV)
        if env_password:
            return cls(username=_FALLBACK_USERNAME, password=env_password)
        return None

    async def _ensure_session(self) -> dict[str, str]:
        """Log into the legacy portal and cache the session cookies."""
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
        if "/portal/login" in resp.url.path:
            raise InventoryPortalWriteError(
                f"Portal login failed — base={self._portal_base} "
                f"username={self._username} final_url={resp.url} "
                f"status={resp.status_code} cookies={sorted(cookies)}"
            )
        self._session_cookies = cookies
        return cookies

    async def patch_device_overrides(
        self,
        *,
        destination_domain: str,
        mac_address: str,
        overrides: str,
    ) -> dict[str, object]:
        """Edit ``data[Phone][overrides]`` for one device via the
        portal form.

        Steps:
          1. GET /portal/inventory/edit/phone/{MAC}/{DOMAIN}?_=<ts>
             — pull current values
          2. Replace data[Phone][overrides] with the new value
          3. POST /portal/inventory/edit/phone/{MAC} with the full
             form body
          4. Confirm 302 → /portal/inventory/index/phones

        ``mac_address`` is the lowercase, no-separator form
        (e.g. ``249ad841b9cc``). If the source captured a colon-
        separated MAC, normalize before calling.

        Returns a diag dict (``form_status``, ``post_status``,
        ``location``, ``fields_replayed``). Raises
        ``InventoryPortalWriteError`` on auth or fatal protocol
        failures.
        """
        cookies = await self._ensure_session()
        # Normalize MAC: strip separators, lowercase.
        mac = re.sub(r"[^0-9A-Fa-f]", "", mac_address).lower()
        if len(mac) != 12:
            raise InventoryPortalWriteError(
                f"Inventory portal: MAC {mac_address!r} does not normalize to 12 hex chars"
            )

        async with httpx.AsyncClient(
            timeout=30.0,
            follow_redirects=False,
            cookies=cookies,
            transport=self._transport,
        ) as client:
            form_url = f"{self._portal_base}/portal/inventory/edit/phone/{mac}/{destination_domain}"
            form_resp = await client.get(
                form_url,
                headers={
                    "X-Requested-With": "XMLHttpRequest",
                    "Referer": f"{self._portal_base}/portal/inventory/index/phones",
                },
            )
            # Session expiry on the form GET: the portal serves the
            # login page HTML at 200. Surface as a re-login retry
            # opportunity (caller could re-call after dropping cookies),
            # but for now treat as a clear error.
            if form_resp.status_code != 200 or "data[Phone][mac]" not in form_resp.text:
                raise InventoryPortalWriteError(
                    f"Inventory form GET failed for MAC={mac} domain={destination_domain}: "
                    f"status={form_resp.status_code} url={form_resp.url} "
                    f"body_head={form_resp.text[:200]!r}"
                )
            fields = _parse_phone_form_fields(form_resp.text)
            if "data[Phone][mac]" not in fields:
                raise InventoryPortalWriteError(
                    f"Inventory form HTML did not include data[Phone][mac] — "
                    f"can't safely replay POST. body_head={form_resp.text[:300]!r}"
                )

            # Replace the override field with the new value. The form
            # also carries data[Phone][mac] / mac_clean / model /
            # line1..16 / notes / dir_inc / resync — we echo them all
            # back to avoid wiping anything.
            fields["data[Phone][overrides]"] = overrides

            # CakePHP forms expect ``_method=POST`` even though we're
            # actually POSTing — leftover from when the framework
            # spoofed PUT/DELETE via this hidden field.
            body: dict[str, str] = {"_method": "POST", **fields}

            post_url = f"{self._portal_base}/portal/inventory/edit/phone/{mac}"
            post_resp = await client.post(
                post_url,
                data=body,
                headers={
                    "Referer": f"{self._portal_base}/portal/inventory/index/phones",
                },
            )

        location = post_resp.headers.get("location", "")
        if post_resp.status_code != 302:
            raise InventoryPortalWriteError(
                f"Inventory save POST for MAC={mac} domain={destination_domain}: "
                f"expected 302, got status={post_resp.status_code} "
                f"body_head={post_resp.text[:200]!r}"
            )
        if "/portal/login" in location:
            raise InventoryPortalWriteError(
                f"Inventory save POST for MAC={mac} session expired: Location={location!r}"
            )
        # Success Location is /portal/inventory/index/phones (or a sub-
        # path with no error). Anything else is suspicious but not a
        # hard failure — surface in diag for the caller.

        return {
            "form_status": form_resp.status_code,
            "post_status": post_resp.status_code,
            "location": location,
            "fields_replayed": sorted(fields),
        }
