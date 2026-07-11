"""Pydantic shape tests for the Phase 2-iii.5 AutoAttendantDetail
family (AutoAttendantDetail, AutoAttendantAudio, AutoAttendantOption).

Section 5 Category A — 6 functions / 6 collected. Pure model_validate
tests; no DB, no HTTP. Validates:
  - Probe Q2 verbatim parse (canonical fixture)
  - _lift_auto_attendant_block before-validator (flatten Option A)
  - _OPTION_KEY_PATTERN regex filter (D4)
  - destination_user polymorphism (user-ext vs "[*]" sentinel)
  - AutoAttendantAudio optional-field handling
  - raw_response captures the un-lifted dict per Discipline 11

S5-L4 file-placement decision: new file (vs extending
test_netsapiens_phones_user_devices.py) per Section 6 Step 2
implementation-time agreement — keeps AA test surface in a single
file ahead of Cat C/D/E additions in Steps 5-7.
"""

from __future__ import annotations

from datetime import datetime

from app.engine.netsapiens.models import (
    AutoAttendantAudio,
    AutoAttendantDetail,
    AutoAttendantOption,
)
from tests.netsapiens_test_helpers import load_fixture


def test_parses_q2_verbatim_pydantic():
    """The full probe Q2 fixture parses cleanly into AutoAttendantDetail
    with all declared fields populated. Sanity-anchors every other
    Cat A test on the canonical wire shape.
    """
    raw = load_fixture("auto_attendant_detail_abcref.json")
    detail = AutoAttendantDetail.model_validate(raw)

    # Identity
    assert detail.attendant_name == "Auto Attendant"
    assert detail.user == "2000"
    assert detail.starting_prompt == "Prompt_200001"
    assert detail.time_frame == "*"

    # Behavior flags (all lifted from auto-attendant block)
    assert detail.flag_3digit_dial == "yes"
    assert detail.flag_4digit_dial == "yes"
    assert detail.flag_5digit_dial == "yes"
    assert detail.flag_no_key_press == "repeat"
    assert detail.flag_unassigned_key_press == "repeat"

    # Audio sub-model
    assert isinstance(detail.audio, AutoAttendantAudio)
    assert detail.audio.filename == "greeting-200001.wav"
    assert detail.audio.ordinal_order == 200001
    assert detail.audio.file_duration_seconds == 33
    assert detail.audio.file_size_kilobytes == "256.14 KB"
    assert isinstance(detail.audio.created_datetime, datetime)
    assert "auth=" in detail.audio.file_access_url
    assert detail.audio.file_script_text == "Auto Attendant"

    # Options (8 entries: option-0 through option-7)
    assert len(detail.options) == 8
    for key in (
        "option-0",
        "option-1",
        "option-2",
        "option-3",
        "option-4",
        "option-5",
        "option-6",
        "option-7",
    ):
        assert key in detail.options
        assert isinstance(detail.options[key], AutoAttendantOption)


def test_lifts_auto_attendant_block_pydantic():
    """The before-validator lifts the auto-attendant nested container's
    contents up to AutoAttendantDetail's top level. Verifies the
    lift mechanic per Section 2 §2.1.3 Option A flatten.
    """
    raw = load_fixture("auto_attendant_detail_abcref.json")
    # Pre-lift: behavior flags + option-N keys live under "auto-attendant"
    assert "3-digit-dial-by-extension" in raw["auto-attendant"]
    assert "option-1" in raw["auto-attendant"]
    assert "3-digit-dial-by-extension" not in raw  # not yet at top level

    detail = AutoAttendantDetail.model_validate(raw)

    # Post-lift: flags accessible as flat top-level attributes
    assert detail.flag_3digit_dial == "yes"
    # Options accessible as flat top-level dict
    assert detail.options["option-1"].destination_user == "4000"


def test_filters_option_keys_per_regex_pydantic():
    """Per Section 1 D4 + _OPTION_KEY_PATTERN regex `^option-[0-9]+$`,
    only option-N (digit) keys land in the options dict. Star (*) and
    pound (#) keys are excluded pending probe; verify by injecting
    synthetic option-* / option-# keys + a non-option key, and asserting
    only the digit-suffix variants are picked up.
    """
    payload = {
        "attendant-name": "Filter Test",
        "user": "9000",
        "starting-prompt": "Prompt_filter",
        "audio": {
            "filename": "filter.wav",
            "ordinal-order": 1,
            "file-duration-seconds": 1.0,
            "file-access-url": "https://example.test/audio",
        },
        "auto-attendant": {
            "3-digit-dial-by-extension": "yes",
            "option-0": {
                "description": "valid digit-0",
                "destination-application": "to-user",
                "destination-user": "100",
            },
            "option-9": {
                "description": "valid digit-9",
                "destination-application": "to-user",
                "destination-user": "109",
            },
            # These three MUST NOT land in the options dict (D4)
            "option-*": {
                "description": "star — excluded pending probe",
                "destination-application": "to-user",
                "destination-user": "200",
            },
            "option-#": {
                "description": "pound — excluded pending probe",
                "destination-application": "to-user",
                "destination-user": "201",
            },
            "not-an-option": {
                "description": "non-option key — not filtered into options",
                "destination-application": "to-user",
                "destination-user": "300",
            },
        },
    }
    detail = AutoAttendantDetail.model_validate(payload)
    assert set(detail.options.keys()) == {"option-0", "option-9"}


def test_destination_user_polymorphic_pydantic():
    """Per Section 1 D5 + D9 / Discipline 21: destination_user accepts
    user-ext strings (`"4000"`, `"221"`) AND the sentinel `"[*]"` for
    SIP URI destinations. Both should round-trip through Pydantic
    without coercion or rejection.
    """
    raw = load_fixture("auto_attendant_detail_abcref.json")
    detail = AutoAttendantDetail.model_validate(raw)

    # option-1: to-user with real ext
    assert detail.options["option-1"].destination_application == "to-user"
    assert detail.options["option-1"].destination_user == "4000"

    # option-7: SIP URI + "[*]" sentinel
    assert detail.options["option-7"].destination_application.startswith("sip:")
    assert detail.options["option-7"].destination_user == "[*]"


def test_option_accepts_unconfigured_routing_pydantic():
    """Live-surfaced on a new customer capture 2026-05-27: NetSapiens
    returns ``option-N`` blocks with just a description (designer
    placeholder) and no routing target set. Both ``destination-
    application`` and ``destination-user`` must be Optional so the
    capture doesn't fail validation — the operator can configure the
    routing post-migration via the destination portal."""
    unconfigured = {
        "description": "AA designer: press 2 (not yet routed)",
    }
    opt = AutoAttendantOption.model_validate(unconfigured)
    assert opt.description == "AA designer: press 2 (not yet routed)"
    assert opt.destination_application is None
    assert opt.destination_user is None


def test_audio_handles_optional_fields_pydantic():
    """AutoAttendantAudio's optional fields (file_size_kilobytes,
    created_datetime, file_script_text, file_source, tts voice/language)
    tolerate missing input. Required-only payload must parse cleanly.
    """
    minimal = {
        "filename": "min.wav",
        "ordinal-order": 1,
        "file-duration-seconds": 1.5,
        "file-access-url": "https://example.test/audio",
    }
    audio = AutoAttendantAudio.model_validate(minimal)
    assert audio.filename == "min.wav"
    assert audio.file_duration_seconds == 1.5
    assert audio.file_size_kilobytes is None
    assert audio.created_datetime is None
    assert audio.file_script_text is None
    assert audio.file_source is None
    assert audio.text_to_speech_voice_id is None
    assert audio.text_to_speech_language is None


def test_raw_response_captures_unlifted_dict_pydantic():
    """Per Discipline 11 + R2-M1 audit semantic: `_NSModel._capture_raw`
    (parent before-validator) runs FIRST, snapshotting the un-lifted
    input. `_lift_auto_attendant_block` (child before-validator) runs
    SECOND, transforming the working dict but NOT touching `raw`.

    Verifies the original auto-attendant container structure is
    preserved verbatim in `detail.raw` even after the lift produces
    a flat top-level model.
    """
    raw = load_fixture("auto_attendant_detail_abcref.json")
    detail = AutoAttendantDetail.model_validate(raw)

    # raw contains the un-lifted wire shape — auto-attendant block intact
    assert "auto-attendant" in detail.raw
    assert "3-digit-dial-by-extension" in detail.raw["auto-attendant"]
    assert "option-1" in detail.raw["auto-attendant"]
    # Flags NOT promoted to raw's top level
    assert "3-digit-dial-by-extension" not in detail.raw

    # And the typed model carries the lifted/parsed shape
    assert detail.flag_3digit_dial == "yes"
    assert "option-1" in detail.options
