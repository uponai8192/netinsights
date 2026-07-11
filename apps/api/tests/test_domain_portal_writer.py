"""Regression coverage for the domain portal writer (v2 PUT via JWT path).

The destination credential's OAuth token v2 PUT is reseller-policy-
locked on Atlantech for several domain fields (caller-id-*, area-code,
emergency-address-id, voicemail-transcription, core-server). The
PORTAL user (1000@MyVoip) has a reseller-admin scope JWT that bypasses
the lock. This writer scrapes the JWT from the portal login response
and replays the same v2 PUT with that JWT.

HTTP is intercepted with ``httpx.MockTransport`` — no live network.
"""

from __future__ import annotations

import httpx

from app.services.migration.domain_portal_writer import (
    AtlantechPortalDomainWriter,
    PortalDomainWriteError,
    _extract_portal_jwt,
)

# --- pure parser ----------------------------------------------------


def test_extract_portal_jwt_finds_token_in_login_html():
    html = (
        "<html><body>"
        "<script>"
        "localStorage.setItem('ns_t', \"eyJ0eXAiOiJKV1Qi.payload.sig\");"
        "</script>"
        "</body></html>"
    )
    assert _extract_portal_jwt(html) == "eyJ0eXAiOiJKV1Qi.payload.sig"


def test_extract_portal_jwt_returns_none_when_absent():
    assert _extract_portal_jwt("<html>nothing here</html>") is None


def test_extract_portal_jwt_handles_single_quotes():
    """Some pages may use single quotes for the JS string literal."""
    html = "<script>localStorage.setItem('ns_t', 'abc.def.ghi')</script>"
    assert _extract_portal_jwt(html) == "abc.def.ghi"


# --- patch_domain_config end-to-end ---------------------------------


def _transport(
    *,
    v2_status: int = 200,
    v2_body: str = '{"status":"success"}',
    log: list[httpx.Request] | None = None,
) -> httpx.MockTransport:
    """MockTransport for an already-authenticated writer. 2026-06-22:
    Atlantech moved /ns-api/v2/domains writes to PUT /domains/{D}
    (POST is now strict-create). The handler now matches PUTs on the
    singular path (path starts with /ns-api/v2/domains/ but is not
    the bare collection)."""

    def handler(request: httpx.Request) -> httpx.Response:
        if log is not None:
            log.append(request)
        if request.method == "PUT" and request.url.path.startswith("/ns-api/v2/domains/"):
            return httpx.Response(v2_status, text=v2_body)
        return httpx.Response(200, text="ok")

    return httpx.MockTransport(handler)


async def test_patch_domain_config_puts_v2_with_jwt_bearer():
    """PUT goes to /ns-api/v2/domains/{D}?synchronous=yes (singular,
    domain in path) with Authorization: Bearer <jwt>. Body is JSON
    with the source fields in dashed form. ``synchronous`` MUST be a
    query param so the API processes synchronously. 2026-06-22:
    changed from POST /domains (upsert) to PUT /domains/{D} after
    Atlantech moved hosts — POST is now strict-create (409 on exists)."""
    log: list[httpx.Request] = []
    writer = AtlantechPortalDomainWriter(
        username="u",
        password="p",
        transport=_transport(log=log),
    )
    writer._session_cookies = {"CAKEPHP": "test"}  # skip login
    writer._portal_jwt = "fake.jwt.token"  # skip JWT scrape

    diag = await writer.patch_domain_config(
        destination_domain="aasasurvey.com.myvoip",
        fields={
            "caller-id-name": "Art A. Swallow",
            "area-code": "610",
            "emergency-address-id": "12345",
        },
        reseller="My-VoIP",
    )
    puts = [r for r in log if r.method == "PUT"]
    assert len(puts) == 1
    # Singular endpoint, domain in path.
    assert puts[0].url.path == "/ns-api/v2/domains/aasasurvey.com.myvoip"
    assert puts[0].url.params.get("synchronous") == "yes"
    assert puts[0].headers.get("authorization") == "Bearer fake.jwt.token"
    assert puts[0].headers.get("content-type") == "application/json"
    import json as _json

    body = _json.loads(puts[0].content.decode())
    # Domain NOT in body (it's in the path now); fields are.
    assert "domain" not in body
    assert body["caller-id-name"] == "Art A. Swallow"
    assert body["area-code"] == "610"
    assert body["emergency-address-id"] == "12345"
    # reseller flows through to the body — required by core1-rkv v2 API.
    assert body["reseller"] == "My-VoIP"
    # synchronous is in the query string, NOT the body.
    assert "synchronous" not in body
    assert diag["v2_status"] == 200
    assert diag["jwt_present"] is True


async def test_patch_domain_config_skips_when_no_jwt_captured():
    """If the login scrape didn't pick up a JWT, the writer can't auth
    the v2 PUT — return a clear diag without attempting the request."""
    log: list[httpx.Request] = []
    writer = AtlantechPortalDomainWriter(
        username="u",
        password="p",
        transport=_transport(log=log),
    )
    writer._session_cookies = {"CAKEPHP": "test"}
    writer._portal_jwt = None  # explicit: no JWT captured

    diag = await writer.patch_domain_config(
        destination_domain="x.myvoip",
        fields={"caller-id-name": "Y"},
    )
    assert log == []  # no request fired
    assert diag["v2_status"] is None
    assert diag["jwt_present"] is False
    assert "no portal JWT" in diag["v2_body_head"]


async def test_patch_domain_config_skips_save_when_no_fields_supplied():
    """All values empty/None → no PUT attempted, mapped=[] returned."""
    log: list[httpx.Request] = []
    writer = AtlantechPortalDomainWriter(
        username="u",
        password="p",
        transport=_transport(log=log),
    )
    writer._session_cookies = {"CAKEPHP": "test"}
    writer._portal_jwt = "fake.jwt.token"

    diag = await writer.patch_domain_config(
        destination_domain="x.myvoip",
        fields={"caller-id-name": "", "area-code": None},
    )
    assert log == []
    assert diag["mapped"] == []
    assert diag["v2_status"] is None


async def test_patch_domain_config_returns_non_2xx_in_diag():
    """Non-2xx v2 response surfaces in diag so the caller's warning
    can flag it — doesn't raise."""
    writer = AtlantechPortalDomainWriter(
        username="u",
        password="p",
        transport=_transport(v2_status=403, v2_body='{"error":"forbidden"}'),
    )
    writer._session_cookies = {"CAKEPHP": "test"}
    writer._portal_jwt = "fake.jwt.token"
    diag = await writer.patch_domain_config(
        destination_domain="x.myvoip",
        fields={"caller-id-name": "Y"},
        reseller="My-VoIP",
    )
    assert diag["v2_status"] == 403
    assert "forbidden" in diag["v2_body_head"]


# --- session shim ---------------------------------------------------


async def test_share_session_from_aa_writer_skips_own_login():
    """When share_session_from is set, the domain writer delegates
    _ensure_session to the AA writer rather than re-logging-in. JWT
    is NOT scraped on that path (the AA writer doesn't capture it)
    so subsequent patch_domain_config would no-op with a clear diag."""
    from app.services.migration.aa_portal_writer import AtlantechPortalAAWriter

    aa = AtlantechPortalAAWriter(username="u", password="p")
    aa._session_cookies = {"CAKEPHP": "from-aa"}

    writer = AtlantechPortalDomainWriter(
        username="u",
        password="p",
        share_session_from=aa,
    )
    cookies = await writer._ensure_session()
    assert cookies == {"CAKEPHP": "from-aa"}
    assert writer._portal_jwt is None  # no JWT on the shared-session path


# --- factory ---------------------------------------------------------


def test_from_env_returns_none_when_password_unset(monkeypatch):
    monkeypatch.delenv("ATLANTECH_PORTAL_PASSWORD", raising=False)
    assert AtlantechPortalDomainWriter.from_env() is None


def test_from_env_builds_when_password_set(monkeypatch):
    monkeypatch.setenv("ATLANTECH_PORTAL_PASSWORD", "secret")
    writer = AtlantechPortalDomainWriter.from_env()
    assert isinstance(writer, AtlantechPortalDomainWriter)


def test_portal_domain_write_error_is_exception():
    assert issubclass(PortalDomainWriteError, Exception)
