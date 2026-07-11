"""Phase 3-MVP Step 7 — smoke tests for the auto_attendant writer.

``POST /autoattendants`` persists only the AA shell; the NetSapiens v2
API drops the menu tier, so the tier is written via the Atlantech
portal form (``AtlantechPortalAAWriter``). A read-first match
re-writes the menu (``patched_exists``). These tests exercise the
create and patch paths with a fake portal writer; the greeting upload
is covered with a stubbed audio download (the real portal I/O is
exercised by live verification). Source ORM rows are transient; only
record_mapping touches the DB.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from app.engine.netsapiens.errors import NetSapiensNotFound
from app.models.preflight_auto_attendant import PreflightAutoAttendant
from app.models.preflight_auto_attendant_menu_node import PreflightAutoAttendantMenuNode
from app.services.migration._helpers import get_destination_id
from app.services.migration.auto_attendant import _has_nested_tiers, write_auto_attendant
from tests.test_migration_helpers import _seed_run

_DEST = "abcrefrigeration.com.myvoip"
_SRC = "abcrefrigeration.com"


class _FakeClient:
    """Fake NetSapiensClient. GET on the autoattendants list returns the
    configured ``autoattendants``; GET on an AA *detail* path returns an
    ``audio`` block keyed by the prompt ordinal (overridable via
    ``audio_detail``); any other GET (user detail) raises
    NetSapiensNotFound. POST to /autoattendants returns the created AA
    with a destination-assigned prompt id; POST to /greetings is
    recorded in ``greeting_posts``; any other POST returns an empty
    JSON object."""

    def __init__(
        self,
        *,
        autoattendants: list | None = None,
        audio_detail: dict | None = None,
    ) -> None:
        self._aas = autoattendants or []
        self._audio_detail = audio_detail
        self.calls: list[tuple[str, str]] = []
        self.greeting_posts: list[dict] = []

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        json_body: dict | None = None,
    ):
        self.calls.append((method, path))
        if method == "POST" and path.endswith("/autoattendants"):
            return {"user": "2000", "starting-prompt": "Prompt_100"}
        if method == "POST" and path.endswith("/greetings"):
            self.greeting_posts.append(json_body or {})
            return {"filename": "greeting-100.wav", "ordinal-order": 100}
        if method == "POST":
            return {}
        if path.endswith("/autoattendants"):
            return self._aas
        if "/autoattendants/" in path:
            # AA detail GET — audio block keyed by the prompt ordinal.
            if self._audio_detail is not None:
                return self._audio_detail
            ordinal = path.rsplit("/", 1)[-1].removeprefix("Prompt_")
            return {
                "audio": {
                    "file-access-url": "https://fake/audio.wav",
                    "ordinal-order": int(ordinal) if ordinal.isdigit() else ordinal,
                }
            }
        raise NetSapiensNotFound(f"GET {path} returned 404", status_code=404)


class _FakePortalWriter:
    """Fake AtlantechPortalAAWriter — records create_aa_shell +
    write_aa_menu calls. create_aa_shell returns ``Prompt_100`` to
    mirror the real portal's destination-assigned prompt id."""

    def __init__(self, shell_prompt: str = "Prompt_100") -> None:
        self.shell_calls: list[dict] = []
        self.menu_calls: list[dict] = []
        self._shell_prompt = shell_prompt

    async def create_aa_shell(self, **kwargs) -> str:
        self.shell_calls.append(kwargs)
        return self._shell_prompt

    async def write_aa_menu(self, **kwargs) -> None:
        self.menu_calls.append(kwargs)


def _aa_and_node():
    aa = PreflightAutoAttendant(
        attendant_name="Auto Attendant",
        source_user_ext="2000",
        starting_prompt="Prompt_200001",
        timeframes=[],
        raw_response={},
    )
    node = PreflightAutoAttendantMenuNode(
        source_user_ext="2000",
        prompt_id="Prompt_200001",
        depth=0,
        parent_auto_attendant_menu_node_id=None,
        flag_3digit_dial="yes",
        flag_no_key_press="repeat",
        flag_unassigned_key_press="repeat",
        options={
            "option-0": {"destination-user": "221", "destination-application": "to-user"},
        },
        raw_response={},
    )
    return aa, node


async def test_write_auto_attendant_creates_via_portal(db_session):
    """Portal path (preferred): when portal_writer is configured, the
    shell is created via portal /add (createuser=1 creates BOTH the
    backing user AND the AA shell with the menu-node defaults the
    Designer JS needs). No v2-API user / AA POSTs fire."""
    tid, run_id = await _seed_run(db_session, slug=f"s7c-{uuid4().hex[:6]}")
    aa, node = _aa_and_node()
    dst = _FakeClient(autoattendants=[])  # no AA on list
    portal = _FakePortalWriter()
    dest_id, action = await write_auto_attendant(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        source_domain=_SRC,
        dest_domain=_DEST,
        auto_attendant=aa,
        menu_nodes=[node],
        source_client=_FakeClient(),
        destination_client=dst,
        portal_writer=portal,
    )
    assert action == "created"
    assert dest_id == "2000:Prompt_200001"
    # Only the read-first list GET on the dest client — no POSTs (portal
    # owns the user + AA shell create).
    assert [m for m, _ in dst.calls] == ["GET"]
    assert len(portal.shell_calls) == 1
    assert portal.shell_calls[0]["aa_user"] == "2000"
    assert portal.shell_calls[0]["attendant_name"] == "Auto Attendant"
    # Menu tier written via the portal form to the portal-assigned prompt.
    assert len(portal.menu_calls) == 1
    assert portal.menu_calls[0]["aa_user"] == "2000"
    assert portal.menu_calls[0]["dest_prompt_id"] == "Prompt_100"
    assert portal.menu_calls[0]["prompt_ordinal"] == 100
    assert "option-0" in portal.menu_calls[0]["options"]
    got = await get_destination_id(db_session, run_id, "auto_attendant", "2000:Prompt_200001")
    assert got == "2000:Prompt_200001"


async def test_write_auto_attendant_creates_v2_fallback_emits_warning(db_session):
    """V2-API fallback (portal_writer=None): the shell is created via
    two v2 POSTs (user + AA) AND a MANUAL ACTION warning is emitted
    flagging that the resulting AA shell is portal-incompatible (the
    Designer click no-ops). Behavior pre-2026-05-26 refactor preserved
    when the env var is unset."""
    from app.services.migration._warnings import install_warning_collector

    tid, run_id = await _seed_run(db_session, slug=f"s7cf-{uuid4().hex[:6]}")
    aa, node = _aa_and_node()
    collected: list[str] = []
    install_warning_collector(collected)
    dst = _FakeClient(autoattendants=[])
    dest_id, action = await write_auto_attendant(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        source_domain=_SRC,
        dest_domain=_DEST,
        auto_attendant=aa,
        menu_nodes=[node],
        source_client=_FakeClient(),
        destination_client=dst,
        portal_writer=None,  # fallback path
    )
    assert action == "created"
    assert dest_id == "2000:Prompt_200001"
    # GET list(no match) → GET user(404) → POST user → POST autoattendant.
    assert [m for m, _ in dst.calls] == ["GET", "GET", "POST", "POST"]
    assert any("portal writer unconfigured" in w and "MANUAL ACTION" in w for w in collected)


async def test_write_auto_attendant_falls_back_to_v2_when_portal_raises(db_session):
    """Re-enabled portal writer (2026-06-20): if the portal create_aa_shell
    raises (session expiry, /portal/home bounce, network error), the
    writer must NOT crash the migration. It emits a WARNING with the
    failure diag and falls back to the v2-API path so the AA at least
    exists with greeting + keypad routing — same as if portal_writer
    had been unconfigured."""
    from app.services.migration._warnings import install_warning_collector

    tid, run_id = await _seed_run(db_session, slug=f"s7fb-{uuid4().hex[:6]}")
    aa, node = _aa_and_node()
    collected: list[str] = []
    install_warning_collector(collected)

    class _BoomPortal(_FakePortalWriter):
        async def create_aa_shell(self, **kwargs) -> str:
            raise RuntimeError(
                "Portal AA add for 2000@dest: session expired both attempts. "
                "attempt_1={'location': '/portal/home'} | attempt_2={'location': '/portal/login'}"
            )

    dst = _FakeClient(autoattendants=[])
    portal = _BoomPortal()
    dest_id, action = await write_auto_attendant(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        source_domain=_SRC,
        dest_domain=_DEST,
        auto_attendant=aa,
        menu_nodes=[node],
        source_client=_FakeClient(),
        destination_client=dst,
        portal_writer=portal,
    )
    assert action == "created"
    assert dest_id == "2000:Prompt_200001"
    # Portal was tried and failed → fell through to v2 path:
    # GET list(no match) → GET user(404) → POST user → POST autoattendant.
    assert [m for m, _ in dst.calls] == ["GET", "GET", "POST", "POST"]
    # Warning surfaces the failure type + the diag prefix.
    assert any(
        "portal create_aa_shell failed" in w
        and "RuntimeError" in w
        and "Falling back to v2-API path" in w
        for w in collected
    )


async def test_write_auto_attendant_patches_when_exists(db_session):
    tid, run_id = await _seed_run(db_session, slug=f"s7s-{uuid4().hex[:6]}")
    aa, node = _aa_and_node()
    # AA already present — POST drops the tier, so a stale shell is
    # repaired by re-writing the menu via the portal form.
    dst = _FakeClient(autoattendants=[{"user": "2000", "starting-prompt": "Prompt_100"}])
    portal = _FakePortalWriter()
    dest_id, action = await write_auto_attendant(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        source_domain=_SRC,
        dest_domain=_DEST,
        auto_attendant=aa,
        menu_nodes=[node],
        source_client=_FakeClient(),
        destination_client=dst,
        portal_writer=portal,
    )
    assert action == "patched_exists"
    assert dest_id == "2000:Prompt_200001"
    # GET list(match) → no further NetSapiens calls.
    assert [m for m, _ in dst.calls] == ["GET"]
    # Menu re-written via the portal form to repair the shell.
    assert len(portal.menu_calls) == 1
    assert portal.menu_calls[0]["dest_prompt_id"] == "Prompt_100"


def _child_node(root: PreflightAutoAttendantMenuNode) -> PreflightAutoAttendantMenuNode:
    """A captured sub-tier node hanging off the root's option-2."""
    return PreflightAutoAttendantMenuNode(
        source_user_ext="2000",
        prompt_id="Prompt_200002",
        depth=1,
        parent_auto_attendant_menu_node_id=root.id,
        parent_option_key="option-2",
        options={},
        raw_response={},
    )


def test_has_nested_tiers_detects_child_node():
    _, root = _aa_and_node()
    # Single root node — a flat, single-tier menu.
    assert _has_nested_tiers([root]) is False
    # Root + a node hanging off option-2 — a nested sub-tier.
    assert _has_nested_tiers([root, _child_node(root)]) is True


async def test_write_auto_attendant_raises_on_nested_tiers(db_session):
    tid, run_id = await _seed_run(db_session, slug=f"s7n-{uuid4().hex[:6]}")
    aa, root = _aa_and_node()
    # A nested source tree must fail loud — never silently flattened.
    with pytest.raises(RuntimeError) as exc:
        await write_auto_attendant(
            session=db_session,
            migration_run_id=run_id,
            tenant_id=tid,
            source_domain=_SRC,
            dest_domain=_DEST,
            auto_attendant=aa,
            menu_nodes=[root, _child_node(root)],
            source_client=_FakeClient(),
            destination_client=_FakeClient(),
            portal_writer=_FakePortalWriter(),
        )
    assert "MANUAL ACTION" in str(exc.value)
    assert "nested" in str(exc.value)


async def _fake_download(url: str) -> bytes:
    """Stand-in for _download_audio — no real network in unit tests."""
    return b"RIFFfake-wav-bytes"


def _aa_and_node_with_audio():
    """An AA whose root node carries a recorded greeting."""
    aa, node = _aa_and_node()
    node.audio_filename = "greeting-200001.wav"
    node.audio_script_text = "Auto Attendant"
    node.tts_voice_id = None
    return aa, node


async def test_write_auto_attendant_uploads_greeting_at_prompt_ordinal(db_session, monkeypatch):
    """A recorded AA greeting is uploaded at the destination prompt's
    ordinal — Prompt_100 binds to greeting index 100 — and the AA
    detail's audio block is re-read to confirm it bound."""
    tid, run_id = await _seed_run(db_session, slug=f"s7g-{uuid4().hex[:6]}")
    aa, node = _aa_and_node_with_audio()
    monkeypatch.setattr("app.services.migration.auto_attendant._download_audio", _fake_download)
    src = _FakeClient()
    dst = _FakeClient(autoattendants=[])
    _, action = await write_auto_attendant(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        source_domain=_SRC,
        dest_domain=_DEST,
        auto_attendant=aa,
        menu_nodes=[node],
        source_client=src,
        destination_client=dst,
        portal_writer=_FakePortalWriter(),
    )
    assert action == "created"
    # Greeting POSTed once, at index = the dest prompt ordinal (Prompt_100).
    assert len(dst.greeting_posts) == 1
    assert dst.greeting_posts[0]["index"] == 100
    assert dst.greeting_posts[0]["base64_file"]
    # Source AA detail re-fetched for a fresh (session-scoped) audio URL.
    assert src.calls[0][0] == "GET"
    assert "Prompt_200001" in src.calls[0][1]


async def test_write_auto_attendant_rewrites_greeting_on_patch(db_session, monkeypatch):
    """Re-running against an existing AA re-uploads the greeting — a
    mis-slotted greeting self-heals on the patch path."""
    tid, run_id = await _seed_run(db_session, slug=f"s7gp-{uuid4().hex[:6]}")
    aa, node = _aa_and_node_with_audio()
    monkeypatch.setattr("app.services.migration.auto_attendant._download_audio", _fake_download)
    dst = _FakeClient(autoattendants=[{"user": "2000", "starting-prompt": "Prompt_100"}])
    _, action = await write_auto_attendant(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        source_domain=_SRC,
        dest_domain=_DEST,
        auto_attendant=aa,
        menu_nodes=[node],
        source_client=_FakeClient(),
        destination_client=dst,
        portal_writer=_FakePortalWriter(),
    )
    assert action == "patched_exists"
    assert len(dst.greeting_posts) == 1
    assert dst.greeting_posts[0]["index"] == 100


async def test_write_auto_attendant_uploads_greeting_when_both_audio_and_tts_set(
    db_session, monkeypatch
):
    """Live-surfaced on Atlantech myvoip 2026-05-25: a source AA may
    carry BOTH a recorded ``audio_filename`` and a TTS ``tts_voice_id``
    (the capture grabs both). NetSapiens plays the recorded audio when
    present, so the writer must upload it regardless of the TTS value
    — pre-fix it silently short-circuited on any non-empty tts_voice_id
    and dropped the recording."""
    tid, run_id = await _seed_run(db_session, slug=f"s7gtts-{uuid4().hex[:6]}")
    aa, node = _aa_and_node_with_audio()
    node.tts_voice_id = "en-US_OliviaV3Voice"  # both audio AND TTS set
    monkeypatch.setattr("app.services.migration.auto_attendant._download_audio", _fake_download)
    dst = _FakeClient(autoattendants=[])
    _, action = await write_auto_attendant(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        source_domain=_SRC,
        dest_domain=_DEST,
        auto_attendant=aa,
        menu_nodes=[node],
        source_client=_FakeClient(),
        destination_client=dst,
        portal_writer=_FakePortalWriter(),
    )
    assert action == "created"
    # Greeting POSTed despite TTS being set — recorded audio wins.
    assert len(dst.greeting_posts) == 1
    assert dst.greeting_posts[0]["index"] == 100


async def test_write_auto_attendant_warns_when_greeting_unbound(db_session, monkeypatch):
    """When the AA detail's audio block does not bind after the greeting
    POST (live-surfaced on Atlantech myvoip 2026-05-25 — v2 API did not
    auto-bind despite spec), the writer emits a MANUAL ACTION warning
    via the collector and completes; it does NOT bail the migration.
    Same downgrade pattern as the portal-write failure (7020586)."""
    tid, run_id = await _seed_run(db_session, slug=f"s7gb-{uuid4().hex[:6]}")
    aa, node = _aa_and_node_with_audio()
    monkeypatch.setattr("app.services.migration.auto_attendant._download_audio", _fake_download)
    collected: list[str] = []
    from app.services.migration._warnings import install_warning_collector

    install_warning_collector(collected)
    # The dest AA detail reports an empty audio block — greeting unbound.
    dst = _FakeClient(autoattendants=[], audio_detail={"audio": []})
    _, action = await write_auto_attendant(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        source_domain=_SRC,
        dest_domain=_DEST,
        auto_attendant=aa,
        menu_nodes=[node],
        source_client=_FakeClient(),
        destination_client=dst,
        portal_writer=_FakePortalWriter(),
    )
    assert action == "created"
    assert any("did not auto-bind" in w and "MANUAL ACTION" in w for w in collected)
