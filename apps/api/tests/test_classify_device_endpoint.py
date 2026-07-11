"""Tests for the classify_device_endpoint dispatcher.

Parametrized over Section 5 §5.5 lock: 18 cases covering all 7
endpoint variants, precedence rules (Acrobits over hardware,
hardware vendor allowlist case-insensitivity), reg-state
normalization (whitespace, case, None), and the Bug 7 ghost-rule
(MAC-null always ghost regardless of reg_state).

Pure unit tests against the service-layer dispatcher. No DB, no
HTTP, no Pydantic — primitive str|None inputs only per the Section
5 §5.1.3 locked signature.
"""

from __future__ import annotations

import pytest

from app.services.preflight import classify_device_endpoint

# (id, device, mac, ua, reg_state, expected_variant)
_CASES: list[tuple[str, str | None, str | None, str | None, str | None, str]] = [
    # ---- Physical phone variants ----
    (
        "physical_phone_active",
        "221c",
        "249ad880eb05",
        "Yealink SIP-T54W 96.86.0.75",
        "registered",
        "physical_phone_active",
    ),
    (
        "physical_phone_inactive",
        "999c",
        "aabbccddeeff",
        "Yealink SIP-T54W 96.86.0.75",
        "unregistered",
        "physical_phone_inactive",
    ),
    (
        "physical_phone_ghost_normal",
        "221",
        None,
        "Yealink SIP-T46S 66.86.0.15",
        "unregistered",
        "physical_phone_ghost",
    ),
    (
        "physical_phone_ghost_edge_registered",  # Bug 7 lock — MAC-null always ghost
        "abc",
        None,
        "Yealink SIP-T54W",
        "registered",
        "physical_phone_ghost",
    ),
    # ---- Acrobits ----
    (
        "acrobits_softphone_basic",
        "221a",
        None,
        "Acrobits SIPIS",
        "registered",
        "acrobits_softphone",
    ),
    (
        "acrobits_precedence_over_hardware",  # Acrobits wins even with hardware UA
        "abc",
        None,
        "Acrobits SIPIS Yealink T54W",
        "registered",
        "acrobits_softphone",
    ),
    (
        "acrobits_case_insensitive",
        "abc",
        None,
        "ACROBITS SIPIS",
        "registered",
        "acrobits_softphone",
    ),
    # ---- NetSapiens built-in mobile ----
    (
        "netsapiens_ios_my_voip",
        "221i",
        None,
        "MY-VOIP/1.8 (build 2154251; iOS 26.1; arm64-neon)",
        "unregistered",
        "netsapiens_mobile_ios",
    ),
    (
        "netsapiens_ios_iphone_marker",
        "abc",
        None,
        "SomeBrand/1.0 (iPhone)",
        "registered",
        "netsapiens_mobile_ios",
    ),
    (
        "netsapiens_android",
        "abc",
        None,
        "MY-VOIP/1.8 (Android 14; arm64)",
        "registered",
        "netsapiens_mobile_android",
    ),
    # ---- Hardware vendor allowlist ----
    (
        "case_insensitive_vendor",  # uppercase still matches
        "abc",
        "aabbccddeeff",
        "YEALINK SIP-T54W",
        "registered",
        "physical_phone_active",
    ),
    (
        "polycom_vendor",
        "abc",
        "aabbccddeeff",
        "Polycom VVX 411",
        "registered",
        "physical_phone_active",
    ),
    (
        "cisco_vendor",
        "abc",
        "aabbccddeeff",
        "Cisco IP Phone 7841",
        "registered",
        "physical_phone_active",
    ),
    # ---- Reg-state normalization ----
    (
        "reg_state_normalization_strip",  # whitespace stripped
        "abc",
        "aabbccddeeff",
        "Yealink T54W",
        " Registered ",
        "physical_phone_active",
    ),
    (
        "reg_state_normalization_case",  # uppercase normalized
        "abc",
        "aabbccddeeff",
        "Yealink T54W",
        "REGISTERED",
        "physical_phone_active",
    ),
    (
        "reg_state_none_treats_as_not_registered",
        "abc",
        "aabbccddeeff",
        "Yealink T54W",
        None,
        "physical_phone_inactive",
    ),
    # ---- Unknown (escape hatch) ----
    (
        "unknown_empty_ua",
        "abc",
        "aabbccddeeff",
        "",
        "registered",
        "unknown_endpoint",
    ),
    (
        "unknown_garbage_ua",
        "abc",
        None,
        "SomeUnknownBrand/2.0",
        "registered",
        "unknown_endpoint",
    ),
]


@pytest.mark.parametrize(
    ("device", "mac", "ua", "reg_state", "expected"),
    [c[1:] for c in _CASES],
    ids=[c[0] for c in _CASES],
)
def test_classify_endpoint(
    device: str | None,
    mac: str | None,
    ua: str | None,
    reg_state: str | None,
    expected: str,
) -> None:
    assert classify_device_endpoint(device, mac, ua, reg_state) == expected


# 2026-05-28 extensions: more softphone vendor UAs + login_username fallback.
# Each case: (label, device, mac, ua, reg_state, login_username, expected)
_SOFTPHONE_EXTENSION_CASES = [
    (
        "bria_softphone_ua",
        "200d",
        None,
        "Bria 5.7 (Windows)",
        "registered",
        "200@d.com",
        "acrobits_softphone",
    ),
    (
        "zoiper_softphone_ua",
        "200z",
        None,
        "Zoiper for iOS 2.16",
        "registered",
        "200@d.com",
        "acrobits_softphone",
    ),
    (
        "microsip_softphone_ua",
        "200d",
        None,
        "MicroSIP/3.21.3",
        "registered",
        "200@d.com",
        "acrobits_softphone",
    ),
    (
        "netsapiens_app_ua",
        "200m",
        None,
        "NetSapiens Mobile/4.8.1 iOS",
        "registered",
        "200@d.com",
        "acrobits_softphone",
    ),
    (
        "fallback_no_ua_match_with_login_username_no_mac",
        "200u",
        None,
        "SomeCustomOperatorClient/1.0",  # no allowlist match — fallback fires
        "registered",
        "200@d.com",
        "acrobits_softphone",
    ),
    (
        "fallback_does_not_trigger_when_mac_present",
        "AABBCCDDEEFF",
        "AA:BB:CC:DD:EE:FF",
        "SomeCustomVendor/2.0",
        "registered",
        "200@d.com",
        "unknown_endpoint",  # MAC present + UA not in either allowlist → stays unknown
    ),
    (
        "fallback_does_not_trigger_when_no_login_username",
        "200u",
        None,
        "SomeOperatorClient/1.0",  # no allowlist match
        "registered",
        None,
        "unknown_endpoint",  # no login_username — can't safely assume user-mode
    ),
    (
        "fallback_does_not_trigger_when_no_ua",
        "200u",
        None,
        None,
        "registered",
        "200@d.com",
        "unknown_endpoint",  # no UA at all → too speculative even with login_username
    ),
]


@pytest.mark.parametrize(
    ("device", "mac", "ua", "reg_state", "login_username", "expected"),
    [c[1:] for c in _SOFTPHONE_EXTENSION_CASES],
    ids=[c[0] for c in _SOFTPHONE_EXTENSION_CASES],
)
def test_classify_endpoint_softphone_extensions(
    device: str | None,
    mac: str | None,
    ua: str | None,
    reg_state: str | None,
    login_username: str | None,
    expected: str,
) -> None:
    """Live-surfaced 2026-05-28 on 24-7fireprotection migration:
    operators run Acrobits desktop, NetSapiens mobile, plus various
    third-party softphones whose UAs don't match the legacy allowlist
    of (acrobits/ios/iphone/android). The extended classifier covers
    common vendor strings + falls back to acrobits_softphone (generic
    user-mode bucket) for unrecognized softphone UAs IF there's no
    MAC AND a login_username is set (the signature of a softphone
    client doing user-credential auth)."""
    assert (
        classify_device_endpoint(device, mac, ua, reg_state, login_username=login_username)
        == expected
    )
