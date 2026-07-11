"""Per-user voicemail-greeting writer tests.

The writer replicates a source user's ``/greetings`` collection onto
the destination at matching ``ordinal-order``. These tests exercise
the read-first skip path, the create / patch paths, the
preserve-dest-orphan behaviour, and the post-write verify (which
raises ``MANUAL ACTION`` if any source ordinal failed to land).
The audio download is stubbed — no real network I/O.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from app.services.migration._helpers import get_destination_id
from app.services.migration.voicemail_greeting import write_user_greetings
from tests.test_migration_helpers import _seed_run

_SRC = "abcrefrigeration.com"
_DEST = "abcrefrigeration.com.myvoip"
_EXT = "4000"


class _FakeClient:
    """Fake NetSapiensClient with a single mutable greetings collection.

    GET returns the current list; POST appends/replaces the entry at
    the request's ``index``. Set ``verify_override`` to make GETs
    after the first one return a fixed list (used to simulate a
    failed verify)."""

    def __init__(
        self,
        *,
        greetings: list[dict] | None = None,
        verify_override: list[dict] | None = None,
    ) -> None:
        self._greetings: list[dict] = list(greetings or [])
        self._verify_override = verify_override
        self._get_count = 0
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
        if method == "POST":
            body = json_body or {}
            self.greeting_posts.append(body)
            ordinal = body.get("index")
            self._greetings = [g for g in self._greetings if g.get("ordinal-order") != ordinal]
            self._greetings.append(
                {"ordinal-order": ordinal, "filename": f"greeting-{ordinal}.wav"}
            )
            return {"filename": f"greeting-{ordinal}.wav", "ordinal-order": ordinal}
        self._get_count += 1
        if self._verify_override is not None and self._get_count >= 2:
            return self._verify_override
        return self._greetings


def _src_greeting(ordinal: int, *, duration: int = 5, script: str = "rec") -> dict:
    """A source greetings list entry as the NetSapiens v2 API shapes it."""
    return {
        "ordinal-order": ordinal,
        "filename": f"greeting-{ordinal}.wav",
        "file-duration-seconds": duration,
        "file-script-text": script,
        "file-access-url": f"https://src/audio?file=greeting-{ordinal}.wav",
    }


async def _fake_download(url: str) -> bytes:
    return b"RIFFfake-wav-bytes"


@pytest.fixture(autouse=True)
def _patch_download(monkeypatch):
    """Every test gets the stubbed download — no real network."""
    monkeypatch.setattr("app.services.migration.voicemail_greeting._download_audio", _fake_download)


async def _run(db_session, slug_prefix: str, src: _FakeClient, dst: _FakeClient):
    tid, run_id = await _seed_run(db_session, slug=f"{slug_prefix}-{uuid4().hex[:6]}")
    ext, action = await write_user_greetings(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        source_domain=_SRC,
        dest_domain=_DEST,
        source_user_ext=_EXT,
        source_client=src,
        destination_client=dst,
    )
    return tid, run_id, ext, action


async def test_creates_when_dest_empty(db_session):
    """Source has 2 greetings, dest empty → both uploaded with their
    source ordinals; action is ``created``."""
    src = _FakeClient(greetings=[_src_greeting(1), _src_greeting(4)])
    dst = _FakeClient(greetings=[])
    _, run_id, ext, action = await _run(db_session, "vmg-c", src, dst)
    assert action == "created"
    assert ext == _EXT
    indexes = sorted(p["index"] for p in dst.greeting_posts)
    assert indexes == [1, 4]
    # Mapping recorded so re-runs see this user as written.
    mapped = await get_destination_id(db_session, run_id, "voicemail_greeting", _EXT)
    assert mapped == _EXT


async def test_uploads_at_source_ordinal_not_default(db_session):
    """A source greeting at slot 4 lands at index=4, NOT auto-assigned
    slot 1 — the slot the user's voicemail-greeting-index references."""
    src = _FakeClient(greetings=[_src_greeting(4)])
    dst = _FakeClient(greetings=[])
    _, _, _, action = await _run(db_session, "vmg-o", src, dst)
    assert action == "created"
    assert len(dst.greeting_posts) == 1
    assert dst.greeting_posts[0]["index"] == 4
    # File payload was carried through.
    assert dst.greeting_posts[0]["base64_file"]
    assert dst.greeting_posts[0]["encoding"] == "audio/wav"


async def test_skipped_when_source_empty(db_session):
    """No source greetings → no uploads, action skipped_exists."""
    src = _FakeClient(greetings=[])
    dst = _FakeClient(greetings=[])
    _, _, _, action = await _run(db_session, "vmg-se", src, dst)
    assert action == "skipped_exists"
    assert dst.greeting_posts == []


async def test_skipped_when_all_ordinals_present(db_session):
    """Re-run with every source ordinal already on dest → read-first
    skip, no re-upload."""
    src = _FakeClient(greetings=[_src_greeting(1), _src_greeting(4)])
    dst = _FakeClient(
        greetings=[
            {"ordinal-order": 1, "filename": "greeting-1.wav"},
            {"ordinal-order": 4, "filename": "greeting-4.wav"},
        ]
    )
    _, _, _, action = await _run(db_session, "vmg-sk", src, dst)
    assert action == "skipped_exists"
    assert dst.greeting_posts == []


async def test_patches_when_partial(db_session):
    """Dest has slot 1, source has slots 1 + 4 → only slot 4 uploads;
    action patched_exists; slot 1 untouched."""
    src = _FakeClient(greetings=[_src_greeting(1), _src_greeting(4)])
    dst = _FakeClient(greetings=[{"ordinal-order": 1, "filename": "greeting-1.wav"}])
    _, _, _, action = await _run(db_session, "vmg-pp", src, dst)
    assert action == "patched_exists"
    assert [p["index"] for p in dst.greeting_posts] == [4]


async def test_preserves_dest_orphan_ordinal(db_session):
    """Dest carries an extra ordinal not in source — leave it alone
    (could be operator-recorded). Upload source's missing slot only."""
    src = _FakeClient(greetings=[_src_greeting(1)])
    dst = _FakeClient(greetings=[{"ordinal-order": 7, "filename": "greeting-7.wav"}])
    _, _, _, action = await _run(db_session, "vmg-po", src, dst)
    assert action == "patched_exists"
    assert [p["index"] for p in dst.greeting_posts] == [1]
    # Final dst state retains both ordinals (the orphan survives).
    final_ordinals = sorted(g.get("ordinal-order") for g in dst._greetings)
    assert final_ordinals == [1, 7]


async def test_warns_when_verify_reports_missing(db_session, capsys):
    """If the post-write GET reports the upload didn't land, the writer
    prints a MANUAL ACTION warning and continues — per the 2026-05-25
    hotfix that converted the verify FATAL to a print warning so per-
    user upload failures don't bail the whole migration chain."""
    src = _FakeClient(greetings=[_src_greeting(1)])
    # Verify GET returns empty regardless of POSTs — simulate a silent
    # destination-side drop.
    dst = _FakeClient(greetings=[], verify_override=[])
    tid, run_id = await _seed_run(db_session, slug=f"vmg-v-{uuid4().hex[:6]}")
    await write_user_greetings(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        source_domain=_SRC,
        dest_domain=_DEST,
        source_user_ext=_EXT,
        source_client=src,
        destination_client=dst,
    )
    out = capsys.readouterr().out
    assert "MANUAL ACTION" in out
    assert "did not land" in out
    assert "WARNING" in out
