"""Regression coverage for the AA portal writer (aa_portal_writer.py).

Locks the portal contract established by live probing (HANDOFF.md
finding #6): the menu tier persists only via the portal designer form,
the save needs the portal-assigned ``application_*`` fields, the save
target is ``/portal/attendants/edit`` (not the form action URL), and a
"Saved N changes" response must be verified by a designer re-read.

HTTP is intercepted with ``httpx.MockTransport`` — no live network.
"""

from __future__ import annotations

from urllib.parse import parse_qsl

import httpx
import pytest

from app.services.migration.aa_portal_writer import (
    PORTAL_UNCONFIGURED_WARNING,
    AtlantechPortalAAWriter,
    _button_resp,
    _harvest_application_fields,
    _harvest_button_resps,
)


def test_button_resp_to_callqueue_maps_to_call_queuing():
    """Live probe on Atlantech myvoip 2026-05-26: portal expects
    ``sip:start@call-queuing`` for a ``to-callqueue`` destination, NOT
    ``sip:start@to-callqueue`` (the catch-all). The catch-all triggered
    the portal-save 503 that blocked every AA migration with a queue
    option."""
    assert _button_resp("to-callqueue") == "sip:start@call-queuing"
    assert _button_resp("to-user") == "sip:start@to-user"
    assert _button_resp("to-queue") == "sip:start@to-queue"
    # SIP URIs pass through verbatim.
    assert _button_resp("sip:foo@bar.com") == "sip:foo@bar.com"
    # Unknown app falls back to the sip:start@ wrap (best-effort).
    assert _button_resp("to-novel-application") == "sip:start@to-novel-application"
    # External-phone-number dialing variants all collapse to the
    # canonical sip:start@to-connection responder. Operator-confirmed
    # 2026-06-22 on 24-7fireprotection AA 4000 option 9: source had
    # destination-application='to-connection-no-timeout' but the dest
    # portal's responder dropdown doesn't recognize the variant, so
    # the option was silently dropped before this mapping was added.
    assert _button_resp("to-connection") == "sip:start@to-connection"
    assert _button_resp("to-connection-no-timeout") == "sip:start@to-connection"
    assert _button_resp("to-connection-add-header") == "sip:start@to-connection"
    # Viirtue-style ``<domain_name>`` custom dial-plan references —
    # the source defines a per-domain dial plan and the AA option
    # references it by name. Destination has no equivalent; collapse
    # to plain to-connection (the option's destination-user is the
    # phone number in the common single-rule case). Live-surfaced
    # on 24-7fireprotection AA 4001 option 1 = '<24-7fireprotection.com_4001>'.
    assert _button_resp("<24-7fireprotection.com_4001>") == "sip:start@to-connection"
    assert _button_resp("<some.other.domain_2000>") == "sip:start@to-connection"


_OPTIONS = {
    "option-1": {"destination-user": "221", "destination-application": "to-user"},
    "option-2": {"destination-user": "4000", "destination-application": "to-user"},
}


def _designer_html(*, buttons_assigned: bool) -> str:
    """A minimal designer form: portal-assigned application_* fields
    plus button_resp inputs (populated iff buttons_assigned)."""
    parts = ["<form>"]
    for d in ("1", "2"):
        parts.append(
            f'<input type="hidden" '
            f'name="data[Attendant][application_directory_1_{d}_choices]" '
            f'value="20000{d}" />'
        )
        parts.append(
            f'<input type="hidden" '
            f'name="data[Attendant][application_repeat_1_{d}_choices]" value="100" />'
        )
        resp = "sip:start@to-user" if buttons_assigned else ""
        parts.append(f'<input name="data[Attendant][button_resp_1_{d}]" value="{resp}" />')
    parts.append("</form>")
    return "".join(parts)


def _transport(designer_html: str, log: list[httpx.Request]) -> httpx.MockTransport:
    """MockTransport for an already-authenticated writer (cookies preset):
    domain-scope GET, designer GET(s), and the save POST."""

    def handler(request: httpx.Request) -> httpx.Response:
        log.append(request)
        path = request.url.path
        if request.method == "POST" and path == "/portal/attendants/edit":
            return httpx.Response(200, text='{"status":200,"message":"Saved 2 changes."}')
        if "/portal/attendants/edit/" in path:  # designer GET (harvest or verify)
            return httpx.Response(200, text=designer_html)
        # /portal/domains (scrape) + /portal/domains/manage/{D}[/{desc}] (scope).
        # An empty body means the description scrape returns None and the
        # writer falls back to /portal/domains/manage/{D} — both paths
        # land here and return 200.
        return httpx.Response(200, text="ok")

    return httpx.MockTransport(handler)


# --- pure parsers ----------------------------------------------------


def test_harvest_application_fields_extracts_only_application_inputs():
    html = (
        '<input name="data[Attendant][application_directory_1_1_choices]" value="200002" />'
        '<input name="data[Attendant][application_message_1_1_hiddenvalue]" value="200013" />'
        '<input name="data[Attendant][button_resp_1_1]" value="x" />'
        '<input name="data[Attendant][starting]" value="Prompt_100" />'
    )
    fields = _harvest_application_fields(html)
    assert fields == {
        "data[Attendant][application_directory_1_1_choices]": "200002",
        "data[Attendant][application_message_1_1_hiddenvalue]": "200013",
    }


def test_harvest_button_resps_maps_digit_to_response():
    html = (
        '<input name="data[Attendant][button_resp_1_1]" value="sip:start@to-user" />'
        '<input name="data[Attendant][button_resp_1_2]" value="" />'
        '<input name="data[Attendant][button_resp_1_star]" value="sip:x" />'
    )
    assert _harvest_button_resps(html) == {
        "1": "sip:start@to-user",
        "2": "",
        "star": "sip:x",
    }


# --- create_aa_shell -------------------------------------------------


def _add_transport(
    *, location: str, status: int = 302, log: list[httpx.Request]
) -> httpx.MockTransport:
    """MockTransport for create_aa_shell: domain-scope GET succeeds,
    POST /portal/attendants/add returns the configured redirect."""

    def handler(request: httpx.Request) -> httpx.Response:
        log.append(request)
        if request.method == "POST" and request.url.path == "/portal/attendants/add":
            return httpx.Response(status, headers={"location": location})
        return httpx.Response(200, text="ok")

    return httpx.MockTransport(handler)


async def test_create_aa_shell_posts_add_payload_and_parses_prompt_from_redirect():
    """Live probe 2026-05-26: the portal create POST has 9 fields
    (createuser=1 + extension + the AA name + a default timeframe +
    intro_enabled=0). Response is 302 with Location pointing at
    /portal/attendants/edit/{ext}@{domain}/Prompt_NNN — the
    portal-assigned prompt id is the suffix."""
    log: list[httpx.Request] = []
    writer = AtlantechPortalAAWriter(
        username="u",
        password="p",
        transport=_add_transport(
            location="/portal/attendants/edit/2113@dest.myvoip/Prompt_211301",
            log=log,
        ),
    )
    writer._session_cookies = {"CAKEPHP": "test"}  # skip login

    prompt = await writer.create_aa_shell(
        destination_domain="dest.myvoip",
        aa_user="2113",
        attendant_name="DELETE",
    )
    assert prompt == "Prompt_211301"
    # Single POST to /add (preceded by the domain-scope GET).
    posts = [r for r in log if r.method == "POST"]
    assert len(posts) == 1
    assert posts[0].url.path == "/portal/attendants/add"
    body = dict(parse_qsl(posts[0].content.decode()))
    assert body["_method"] == "POST"
    assert body["data[Attendant][starting]"] == "new"
    assert body["data[Attendant][createuser]"] == "1"
    assert body["data[Attendant][extension]"] == "2113"
    assert body["data[Attendant][name]"] == "DELETE"
    assert body["data[Attendant][time_frame]"] == "default (all the time)"
    assert body["data[Attendant][intro_enabled]"] == "0"


async def test_create_aa_shell_raises_when_not_302():
    """The portal indicates success with a 302 redirect. Anything else
    (200, 5xx, etc.) is an error — fail loud with the response body so
    the operator sees what the portal complained about."""
    log: list[httpx.Request] = []
    writer = AtlantechPortalAAWriter(
        username="u",
        password="p",
        transport=_add_transport(location="", status=200, log=log),
    )
    writer._session_cookies = {"CAKEPHP": "test"}

    with pytest.raises(RuntimeError, match="expected 302"):
        await writer.create_aa_shell(
            destination_domain="dest.myvoip",
            aa_user="2113",
            attendant_name="DELETE",
        )


async def test_create_aa_shell_raises_when_location_has_no_prompt():
    """A 302 without a Prompt_NNN suffix in Location means the create
    didn't actually allocate a prompt — surface as a loud failure."""
    log: list[httpx.Request] = []
    writer = AtlantechPortalAAWriter(
        username="u",
        password="p",
        transport=_add_transport(location="/portal/home", log=log),
    )
    writer._session_cookies = {"CAKEPHP": "test"}

    with pytest.raises(RuntimeError, match="no Prompt_NNN suffix"):
        await writer.create_aa_shell(
            destination_domain="dest.myvoip",
            aa_user="2113",
            attendant_name="DELETE",
        )


# --- write_aa_menu ---------------------------------------------------


async def test_write_aa_menu_posts_button_and_application_fields():
    log: list[httpx.Request] = []
    writer = AtlantechPortalAAWriter(
        username="u", password="p", transport=_transport(_designer_html(buttons_assigned=True), log)
    )
    writer._session_cookies = {"CAKEPHP": "test"}  # skip login

    await writer.write_aa_menu(
        destination_domain="abc.myvoip",
        aa_user="2000",
        dest_prompt_id="Prompt_100",
        prompt_ordinal=100,
        attendant_name="AA",
        options=_OPTIONS,
    )

    post = next(r for r in log if r.method == "POST")
    body = dict(parse_qsl(post.content.decode()))
    # Button fields for an assigned digit.
    assert body["data[Attendant][button_resp_1_1]"] == "sip:start@to-user"
    assert body["data[Attendant][button_dest_1_1]"] == "221"
    # Portal-assigned application_* fields harvested from the designer form.
    assert body["data[Attendant][application_directory_1_1_choices]"] == "200001"
    assert body["data[Attendant][application_repeat_1_1_choices]"] == "100"


async def test_write_aa_menu_save_target_is_edit_not_form_action():
    log: list[httpx.Request] = []
    writer = AtlantechPortalAAWriter(
        username="u", password="p", transport=_transport(_designer_html(buttons_assigned=True), log)
    )
    writer._session_cookies = {"CAKEPHP": "test"}

    await writer.write_aa_menu(
        destination_domain="abc.myvoip",
        aa_user="2000",
        dest_prompt_id="Prompt_100",
        prompt_ordinal=100,
        attendant_name="AA",
        options=_OPTIONS,
    )

    post = next(r for r in log if r.method == "POST")
    # Save goes to the bare endpoint, not /edit/{user}@{domain}/{prompt}.
    assert post.url.path == "/portal/attendants/edit"
    # And the save IS followed by a verification GET of the designer form.
    after_post = log[log.index(post) + 1 :]
    assert any(r.method == "GET" and "/portal/attendants/edit/" in r.url.path for r in after_post)


async def test_write_aa_menu_raises_when_readback_shows_no_routing():
    # Designer re-read shows empty buttons — the "Saved 2 changes"
    # response must not be trusted.
    log: list[httpx.Request] = []
    writer = AtlantechPortalAAWriter(
        username="u",
        password="p",
        transport=_transport(_designer_html(buttons_assigned=False), log),
    )
    writer._session_cookies = {"CAKEPHP": "test"}

    with pytest.raises(RuntimeError, match="did not persist"):
        await writer.write_aa_menu(
            destination_domain="abc.myvoip",
            aa_user="2000",
            dest_prompt_id="Prompt_100",
            prompt_ordinal=100,
            attendant_name="AA",
            options=_OPTIONS,
        )


# --- configuration ---------------------------------------------------


def test_from_env_returns_none_when_password_unset(monkeypatch):
    monkeypatch.delenv("ATLANTECH_PORTAL_PASSWORD", raising=False)
    assert AtlantechPortalAAWriter.from_env() is None


def test_from_env_builds_writer_when_password_set(monkeypatch):
    monkeypatch.setenv("ATLANTECH_PORTAL_PASSWORD", "secret")
    writer = AtlantechPortalAAWriter.from_env()
    assert isinstance(writer, AtlantechPortalAAWriter)


def test_unconfigured_warning_states_the_manual_action():
    """2026-06-01: AA portal writer is gated entirely on
    destination credential.portal_username/portal_password (no more
    env-var fallback). The warning text reflects the new self-serve
    flow (operators set portal auth via the Credentials page Portal
    auth button)."""
    assert "portal_username" in PORTAL_UNCONFIGURED_WARNING
    assert "portal_password" in PORTAL_UNCONFIGURED_WARNING
    assert "Portal auth" in PORTAL_UNCONFIGURED_WARNING
    assert "MANUAL ACTION" in PORTAL_UNCONFIGURED_WARNING
