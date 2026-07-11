"""Pydantic models for NetSapiens v2 entity responses.

Field naming conversion happens here. NetSapiens v2 uses kebab-case in JSON
(``area-code``, ``caller-id-number``). Python and Postgres use snake_case.
Each field maps the kebab form to its snake form via ``Field(alias=...)``.
``populate_by_name=True`` lets internal code construct with snake_case keys
too (useful for hand-built tests).

Every model carries a ``raw`` field containing the full unmodified API
response. This is the audit trail and recovery path if we add structured
columns later — ``raw`` is the source of truth. ``exclude=True`` on the
field keeps it out of API responses produced by ``.model_dump()`` so
internal raw data doesn't leak to clients (callers that want raw data
read ``.raw`` directly).
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Discriminator, Field, model_validator

# Phase 2-iii.5 D4 lock: option-N key filter for AutoAttendantDetail's
# before-validator. Star (*) and pound (#) DTMF keys are NOT included
# pending empirical probe confirmation (probe Q2 observed only
# option-0 through option-7). Single edit point if a future probe
# surfaces option-* / option-# keys.
_OPTION_KEY_PATTERN = re.compile(r"^option-[0-9]+$")


class _NSModel(BaseModel):
    """Shared base: populate-by-name + raw catch-all + before-validator capture."""

    model_config = ConfigDict(populate_by_name=True, extra="allow")

    # ``exclude=True`` keeps the raw bag out of API responses; consumers that
    # want raw data read ``.raw`` directly. ``default_factory=dict`` so
    # validation never sees a missing-required-field error on this internal slot.
    raw: dict[str, Any] = Field(default_factory=dict, exclude=True)

    @model_validator(mode="before")
    @classmethod
    def _capture_raw(cls, data: Any) -> Any:
        """Copy the input dict into ``raw`` before alias resolution runs."""
        if isinstance(data, dict):
            # Don't mutate caller's dict; snapshot it.
            return {**data, "raw": dict(data)}
        return data


class Domain(_NSModel):
    """A NetSapiens v2 domain (workspace/tenant) configuration record.

    Fields mirror the probed Viirtue response (~40 fields) — see
    ``apps/api/tests/fixtures/netsapiens/domain_claude_com_mv.json``. Most
    booleans arrive as the string ``"yes"`` / ``"no"`` — kept as ``str`` here
    (no coercion); callers that care convert at the consumption point.
    """

    # Identity
    domain: str
    reseller: str | None = None
    description: str | None = None

    # Basic + Defaults
    email_send_from_address: str | None = Field(default=None, alias="email-send-from-address")
    domain_type: str | None = Field(default=None, alias="domain-type")
    is_domain_locked: str | None = Field(default=None, alias="is-domain-locked")
    single_sign_on_enabled: str | None = Field(default=None, alias="single-sign-on-enabled")
    dial_policy: str | None = Field(default=None, alias="dial-policy")
    dial_plan: str | None = Field(default=None, alias="dial-plan")
    language_token: str | None = Field(default=None, alias="language-token")
    time_zone: str | None = Field(default=None, alias="time-zone")

    # Caller ID + emergency
    area_code: int | None = Field(default=None, alias="area-code")
    caller_id_name: str | int | None = Field(default=None, alias="caller-id-name")
    caller_id_number: str | int | None = Field(default=None, alias="caller-id-number")
    caller_id_number_emergency: str | int | None = Field(
        default=None, alias="caller-id-number-emergency"
    )
    emergency_address_id: str | None = Field(default=None, alias="emergency-address-id")

    # MoH / VM behavior toggles
    music_on_hold_enabled: str | None = Field(default=None, alias="music-on-hold-enabled")
    music_on_hold_randomized_enabled: str | None = Field(
        default=None, alias="music-on-hold-randomized-enabled"
    )
    music_on_ring_enabled: str | None = Field(default=None, alias="music-on-ring-enabled")
    voicemail_transcription_enabled: str | None = Field(
        default=None, alias="voicemail-transcription-enabled"
    )
    voicemail_user_control_enabled: str | None = Field(
        default=None, alias="voicemail-user-control-enabled"
    )

    # Limits
    limits_max_users: int | None = Field(default=None, alias="limits-max-users")
    limits_max_departments: int | None = Field(default=None, alias="limits-max-departments")
    limits_max_sites: int | None = Field(default=None, alias="limits-max-sites")
    limits_max_auto_attendants: int | None = Field(default=None, alias="limits-max-auto-attendants")
    limits_max_call_queues: int | None = Field(default=None, alias="limits-max-call-queues")
    limits_max_conferences: int | None = Field(default=None, alias="limits-max-conferences")
    limits_max_active_calls_total: int | None = Field(
        default=None, alias="limits-max-active-calls-total"
    )
    limits_max_active_calls_offnet: int | None = Field(
        default=None, alias="limits-max-active-calls-offnet"
    )
    limits_max_fax_accounts: int | None = Field(default=None, alias="limits-max-fax-accounts")
    limits_max_subscriber_resources_total: int | None = Field(
        default=None, alias="limits-max-subscriber-resources-total"
    )

    # NetSapiens spells this one camelCase in the probe response — preserved.
    max_call_minute: int | None = Field(default=None, alias="maxCallMinute")

    # Recording + STIR
    recording_configuration: str | None = Field(default=None, alias="recording-configuration")
    is_stir_enabled: str | None = Field(default=None, alias="is-stir-enabled")
    is_ivr_forward_change_blocked: str | None = Field(
        default=None, alias="is-ivr-forward-change-blocked"
    )


class Address(_NSModel):
    """A NetSapiens v2 address record (E911 / location).

    The ``user`` field carries one of three sentinel shapes (per
    Phase 2-iv.2 Section 1 D10):
      - ``user == "*"`` → domain-default address (single per domain).
      - ``user == "address_endpoint"`` → caller-ID register entry. The
        address-name field is also "address_endpoint" and the
        emergency-address-id is phone-number-formatted (no "a-" prefix).
      - ``user == "<ext>"`` → potentially user-level or device-level
        override. The captured response shape is identical between
        user-scope and device-scope; scope is determined at the
        service layer via reference derivation against captured
        preflight_user / preflight_user_device rows.

    ``domain_default`` is a real boolean; addresses also carry the
    ``address-formatted-pidflo`` field (PIDF-LO XML envelope, multi-line).
    Per Phase 2-iv.2 Q4 empirical finding, only the domain-default record
    carries PIDF-LO; per-user/per-device overrides have empty PIDF-LO and
    rely on the destination platform regenerating it at registration time.
    """

    # Identity
    emergency_address_id: str = Field(alias="emergency-address-id")
    domain: str
    user: str  # "*" for domain-default; user_id otherwise
    domain_default: bool = False

    # Structured address fields
    address_name: str | None = Field(default=None, alias="address-name")
    caller_name: str | None = Field(default=None, alias="caller-name")
    address_line_1: str | None = Field(default=None, alias="address-line-1")
    address_line_2: str | None = Field(default=None, alias="address-line-2")
    address_city: str | None = Field(default=None, alias="address-city")
    address_state_province_abbreviation: str | None = Field(
        default=None, alias="address-state-province-abbreviation"
    )
    address_postal_code: str | None = Field(default=None, alias="address-postal-code")
    address_country_abbreviation: str | None = Field(
        default=None, alias="address-country-abbreviation"
    )
    address_location_description: str | None = Field(
        default=None, alias="address-location-description"
    )

    # Telco + E911
    carrier: str | None = None
    ip_address_public: str | None = Field(default=None, alias="ip-address-public")
    address_formatted_pidflo: str | None = Field(default=None, alias="address-formatted-pidflo")
    address_formatted_pretty: str | None = Field(default=None, alias="address-formatted-pretty")


class PhoneNumber(_NSModel):
    """A NetSapiens v2 phone number (DID) record owned by a domain.

    User-input fields (``dest-user``, ``dial-translation``,
    ``dial-rule-parameter``) declare ``str | int | None`` — NetSapiens
    returns the value in whatever JSON type the original input used,
    so a numeric extension comes back as ``int`` while a queue/AA name
    comes back as ``str``. The service layer coerces to ``str`` at DB
    write via ``_stringify``. See HANDOFF.md "Polymorphic user-input
    fields."
    """

    phonenumber: str
    domain: str
    dest_user: str | int | None = Field(default=None, alias="dest-user")
    dest_type: str | None = Field(default=None, alias="dest-type")
    dial_policy: str | None = Field(default=None, alias="dial-policy")
    dial_translation: str | int | None = Field(default=None, alias="dial-translation")
    dial_rule_application: str | None = Field(default=None, alias="dial-rule-application")
    dial_rule_parameter: str | int | None = Field(default=None, alias="dial-rule-parameter")
    dial_rule_description: str | None = Field(default=None, alias="dial-rule-description")
    enable: str | None = None
    notes: str | None = None


class TimeFrameDaysOfWeekEntry(_NSModel):
    """One row of a TimeFrameDaysOfWeek's nested schedule array.

    14 day-time-pair fields (sun..sat x begin-1/end-1/begin-2/end-2)
    capture two windows per day. Empty string means "this window
    unused" in the real API. 8 recurrence-* fields plus
    ``timeframe-expiry-datetime`` and ``timeframe-next-observance-datetime``
    capture the recurrence metadata block verbatim.
    """

    domain: str | None = None
    timeframe_id: str | None = Field(default=None, alias="timeframe-id")
    ordinal_order: int | None = Field(default=None, alias="ordinal-order")

    # 14 day-time-pair fields
    timeframe_weekly_sunday_begin_time_1: str | None = Field(
        default=None, alias="timeframe-weekly-sunday-begin-time-1"
    )
    timeframe_weekly_sunday_end_time_1: str | None = Field(
        default=None, alias="timeframe-weekly-sunday-end-time-1"
    )
    timeframe_weekly_sunday_begin_time_2: str | None = Field(
        default=None, alias="timeframe-weekly-sunday-begin-time-2"
    )
    timeframe_weekly_sunday_end_time_2: str | None = Field(
        default=None, alias="timeframe-weekly-sunday-end-time-2"
    )
    timeframe_weekly_monday_begin_time_1: str | None = Field(
        default=None, alias="timeframe-weekly-monday-begin-time-1"
    )
    timeframe_weekly_monday_end_time_1: str | None = Field(
        default=None, alias="timeframe-weekly-monday-end-time-1"
    )
    timeframe_weekly_monday_begin_time_2: str | None = Field(
        default=None, alias="timeframe-weekly-monday-begin-time-2"
    )
    timeframe_weekly_monday_end_time_2: str | None = Field(
        default=None, alias="timeframe-weekly-monday-end-time-2"
    )
    timeframe_weekly_tuesday_begin_time_1: str | None = Field(
        default=None, alias="timeframe-weekly-tuesday-begin-time-1"
    )
    timeframe_weekly_tuesday_end_time_1: str | None = Field(
        default=None, alias="timeframe-weekly-tuesday-end-time-1"
    )
    timeframe_weekly_tuesday_begin_time_2: str | None = Field(
        default=None, alias="timeframe-weekly-tuesday-begin-time-2"
    )
    timeframe_weekly_tuesday_end_time_2: str | None = Field(
        default=None, alias="timeframe-weekly-tuesday-end-time-2"
    )
    timeframe_weekly_wednesday_begin_time_1: str | None = Field(
        default=None, alias="timeframe-weekly-wednesday-begin-time-1"
    )
    timeframe_weekly_wednesday_end_time_1: str | None = Field(
        default=None, alias="timeframe-weekly-wednesday-end-time-1"
    )
    timeframe_weekly_wednesday_begin_time_2: str | None = Field(
        default=None, alias="timeframe-weekly-wednesday-begin-time-2"
    )
    timeframe_weekly_wednesday_end_time_2: str | None = Field(
        default=None, alias="timeframe-weekly-wednesday-end-time-2"
    )
    timeframe_weekly_thursday_begin_time_1: str | None = Field(
        default=None, alias="timeframe-weekly-thursday-begin-time-1"
    )
    timeframe_weekly_thursday_end_time_1: str | None = Field(
        default=None, alias="timeframe-weekly-thursday-end-time-1"
    )
    timeframe_weekly_thursday_begin_time_2: str | None = Field(
        default=None, alias="timeframe-weekly-thursday-begin-time-2"
    )
    timeframe_weekly_thursday_end_time_2: str | None = Field(
        default=None, alias="timeframe-weekly-thursday-end-time-2"
    )
    timeframe_weekly_friday_begin_time_1: str | None = Field(
        default=None, alias="timeframe-weekly-friday-begin-time-1"
    )
    timeframe_weekly_friday_end_time_1: str | None = Field(
        default=None, alias="timeframe-weekly-friday-end-time-1"
    )
    timeframe_weekly_friday_begin_time_2: str | None = Field(
        default=None, alias="timeframe-weekly-friday-begin-time-2"
    )
    timeframe_weekly_friday_end_time_2: str | None = Field(
        default=None, alias="timeframe-weekly-friday-end-time-2"
    )
    timeframe_weekly_saturday_begin_time_1: str | None = Field(
        default=None, alias="timeframe-weekly-saturday-begin-time-1"
    )
    timeframe_weekly_saturday_end_time_1: str | None = Field(
        default=None, alias="timeframe-weekly-saturday-end-time-1"
    )
    timeframe_weekly_saturday_begin_time_2: str | None = Field(
        default=None, alias="timeframe-weekly-saturday-begin-time-2"
    )
    timeframe_weekly_saturday_end_time_2: str | None = Field(
        default=None, alias="timeframe-weekly-saturday-end-time-2"
    )

    # 8 recurrence-* + expiry + observance
    timeframe_recurrence_begin_date: str | None = Field(
        default=None, alias="timeframe-recurrence-begin-date"
    )
    timeframe_recurrence_type: str | None = Field(default=None, alias="timeframe-recurrence-type")
    timeframe_recurrence_custom_interval_count: str | None = Field(
        default=None, alias="timeframe-recurrence-custom-interval-count"
    )
    timeframe_recurrence_custom_interval: str | None = Field(
        default=None, alias="timeframe-recurrence-custom-interval"
    )
    timeframe_recurrence_custom_interval_option: str | None = Field(
        default=None, alias="timeframe-recurrence-custom-interval-option"
    )
    timeframe_recurrence_end_option: str | None = Field(
        default=None, alias="timeframe-recurrence-end-option"
    )
    timeframe_recurrence_end_date: str | None = Field(
        default=None, alias="timeframe-recurrence-end-date"
    )
    timeframe_expiry_datetime: str | None = Field(default=None, alias="timeframe-expiry-datetime")
    # Real probe shows ``[]``; persist as a list so populated observance
    # dates land losslessly if a future record carries them.
    timeframe_next_observance_datetime: list[Any] = Field(
        default_factory=list,
        alias="timeframe-next-observance-datetime",
    )


class TimeFrameAlways(_NSModel):
    """A NetSapiens v2 time-frame with ``timeframe-type="always"``.

    Sparse list-record shape — no nested schedule data. Used for
    always-active frames (no time restriction). The list endpoint
    returns this shape directly; there is no detail-endpoint
    enrichment needed.
    """

    timeframe_type: Literal["always"] = Field(alias="timeframe-type")
    timeframe_name: str = Field(alias="timeframe-name")
    timeframe_id: str | None = Field(default=None, alias="timeframe-id")
    domain: str
    user: str | None = None


class TimeFrameDaysOfWeek(_NSModel):
    """A NetSapiens v2 time-frame with ``timeframe-type="days-of-week"``.

    Carries the nested ``timeframe-days-of-week-array`` with per-day
    begin/end window pairs. The list endpoint returns the full nested
    array (real probe data confirms this); no N+1 detail fetch needed.

    ``end_on`` arrives underscored from the API where every sibling
    field is kebab-case. See HANDOFF.md "Inconsistent casing on a
    single field."
    """

    timeframe_type: Literal["days-of-week"] = Field(alias="timeframe-type")
    timeframe_name: str = Field(alias="timeframe-name")
    timeframe_id: str | None = Field(default=None, alias="timeframe-id")
    domain: str
    user: str | None = None
    end_on: str | None = Field(default=None, alias="end_on")
    timeframe_days_of_week_array: list[TimeFrameDaysOfWeekEntry] = Field(
        default_factory=list,
        alias="timeframe-days-of-week-array",
    )


class TimeFrameSpecificDates(_NSModel):
    """A NetSapiens v2 time-frame with ``timeframe-type="specific-dates"``.

    Live-surfaced on fontainmechanical.com.mv 2026-05-26: NetSapiens
    supports a third timeframe type for date-range / recurring-rule
    schedules (e.g., holidays, one-off events). The field shape
    includes ``timeframe-recurrence-rrule`` + date arrays that don't
    match the days-of-week per-day-window schema.

    Phase 3-MVP scope: capture the identity fields + everything else
    losslessly via the raw_response blob (``_capture_raw`` already
    stores the full payload on _NSModel). The migration writer
    currently sends ``timeframe-type="specific-dates"`` without the
    date-array fields, so the destination creates an empty shell —
    operator handles the date config manually. Surface a MANUAL
    ACTION warning per specific-dates frame so the gap is loud, not
    silent.

    ``model_config.extra="allow"`` lets unknown fields flow through
    without validation failures (matches the operator-blocking goal
    — we want capture to succeed even for shapes we haven't fully
    modeled yet)."""

    model_config = ConfigDict(populate_by_name=True, extra="allow")

    timeframe_type: Literal["specific-dates"] = Field(alias="timeframe-type")
    timeframe_name: str = Field(alias="timeframe-name")
    timeframe_id: str | None = Field(default=None, alias="timeframe-id")
    domain: str
    user: str | None = None


# Tagged-union dispatch on the ``timeframe-type`` discriminator.
# Pydantic v2's Discriminator requires the discriminator field to be
# present in JSON — every shape carries ``timeframe-type`` on the list
# endpoint (real probe data: probes/12_timeframes_domain_scoped.json).
# The Phase 2-ii fix-up's N+1 detail-fetch was dropped in 2-ii.5 —
# real list responses are self-sufficient and the detail endpoint
# wouldn't carry the discriminator anyway.
#
# Variants: ``always`` (no schedule data), ``days-of-week`` (per-day
# windows), ``specific-dates`` (date ranges / recurrence rules; live-
# surfaced on fontainmechanical.com.mv 2026-05-26).
TimeFrame = Annotated[
    TimeFrameAlways | TimeFrameDaysOfWeek | TimeFrameSpecificDates,
    Discriminator("timeframe_type"),
]


class DialRule(_NSModel):
    """A NetSapiens v2 dial-rule record.

    Each rule lives under a dial plan; the dial-plan name is supplied by
    the path (``/domains/{d}/dialplans/{d}/dialrules``). The captured
    ``dial-plan`` field echoes it back for cross-reference.

    The ``dialrule`` field is a base64-encoded identifier the API uses to
    address the rule individually.

    User-input fields (the nine ``...-user``, ``...-parameter``,
    ``...-source-name``, ``...-to-uri``, ``...-responder`` columns)
    declare ``str | int | None``. NetSapiens returns whatever JSON type
    the original input used — a numeric extension comes back as
    ``int``, a named target as ``str``, substitution tokens like
    ``"<OwnDomain>"`` as ``str``. The service layer coerces to ``str``
    at DB write via ``_stringify``. See HANDOFF.md "Polymorphic
    user-input fields."
    """

    dialrule: str
    domain: str | None = None
    dial_plan: str | None = Field(default=None, alias="dial-plan")
    dial_rule_description: str | None = Field(default=None, alias="dial-rule-description")
    dial_rule_matching_from_user: str | int | None = Field(
        default=None, alias="dial-rule-matching-from-user"
    )
    dial_rule_matching_request_user: str | int | None = Field(
        default=None, alias="dial-rule-matching-request-user"
    )
    dial_rule_matching_to_user: str | int | None = Field(
        default=None, alias="dial-rule-matching-to-user"
    )
    dial_rule_matching_to_host: str | None = Field(default=None, alias="dial-rule-matching-to-host")
    dial_rule_matching_to_uri: str | int | None = Field(
        default=None, alias="dial-rule-matching-to-uri"
    )
    dial_rule_application: str | None = Field(default=None, alias="dial-rule-application")
    dial_rule_parameter: str | int | None = Field(default=None, alias="dial-rule-parameter")
    dial_rule_translation_destination_user: str | int | None = Field(
        default=None, alias="dial-rule-translation-destination-user"
    )
    dial_rule_translation_destination_host: str | None = Field(
        default=None, alias="dial-rule-translation-destination-host"
    )
    dial_rule_translation_source_name: str | int | None = Field(
        default=None, alias="dial-rule-translation-source-name"
    )
    dial_rule_translation_source_user: str | int | None = Field(
        default=None, alias="dial-rule-translation-source-user"
    )
    dial_rule_translation_source_host: str | None = Field(
        default=None, alias="dial-rule-translation-source-host"
    )
    dial_rule_responder: str | int | None = Field(default=None, alias="dial-rule-responder")
    priority: int | None = None
    time_frame: str | None = Field(default=None, alias="time-frame")
    enable: str | None = None


# ----- Phase 2-iii: User capture (unified across service-codes) ---------------


class User(_NSModel):
    """A NetSapiens v2 user record from /domains/{d}/users[/{ext}].

    Single class across all ``service-code`` variants. Variant dispatch
    happens at the service layer via ``classify_user(raw)`` — NOT a
    Pydantic Discriminator. See HANDOFF.md "classify_user normalization
    pattern" for the rationale.

    Polymorphic fields (``str | int | None`` per banked discipline):
      - caller_id_name, caller_id_number, caller_id_number_emergency
      - voicemail_greeting_index (probe shows int 1, int 4, and "")

    Service-layer ``_stringify`` coerces these to TEXT at DB write.
    The list endpoint (``/users``) and detail endpoint (``/users/{ext}``)
    return the same shape minus ``recording-configuration``, which is
    only on detail. N+1 detail fetch is load-bearing for compliance
    (Section 4 D1).
    """

    # Identity
    domain: str
    user: str  # extension (the source_user_ext key)
    login_username: str = Field(alias="login-username")
    service_code: str | None = Field(default=None, alias="service-code")

    # Name + scope
    name_first_name: str | None = Field(default=None, alias="name-first-name")
    name_last_name: str | None = Field(default=None, alias="name-last-name")
    user_scope: str | None = Field(default=None, alias="user-scope")
    department: str | None = None
    site: str | None = None
    language_token: str | None = Field(default=None, alias="language-token")
    time_zone: str | None = Field(default=None, alias="time-zone")

    # Caller ID (polymorphic str|int)
    area_code: int | None = Field(default=None, alias="area-code")
    caller_id_name: str | int | None = Field(default=None, alias="caller-id-name")
    caller_id_number: str | int | None = Field(default=None, alias="caller-id-number")
    caller_id_number_emergency: str | int | None = Field(
        default=None, alias="caller-id-number-emergency"
    )

    # E911
    emergency_address_id: str | None = Field(default=None, alias="emergency-address-id")
    emergency_address_source: str | None = Field(default=None, alias="emergency-address-source")

    # Dial
    dial_plan: str | None = Field(default=None, alias="dial-plan")
    dial_policy: str | None = Field(default=None, alias="dial-policy")

    # Compliance (load-bearing — detail endpoint only)
    recording_configuration: str | None = Field(default=None, alias="recording-configuration")
    call_recordings_hide_from_others_enabled: str | None = Field(
        default=None, alias="call-recordings-hide-from-others-enabled"
    )

    # Account
    email: str | None = None
    voicemail_login_pin: str | None = Field(default=None, alias="voicemail-login-pin")
    mfa: list[Any] = Field(default_factory=list)

    # Voicemail config
    vmail_type: str | None = Field(default=None, alias="vmailType")  # camelCase in API
    voicemail_enabled: str | None = Field(default=None, alias="voicemail-enabled")
    voicemail_transcription_enabled: str | None = Field(
        default=None, alias="voicemail-transcription-enabled"
    )
    voicemail_greeting_index: str | int | None = Field(
        default=None, alias="voicemail-greeting-index"
    )
    voicemail_playback_announce_caller_id: str | None = Field(
        default=None, alias="voicemail-playback-announce-caller-id"
    )
    voicemail_playback_announce_date_time_received: str | None = Field(
        default=None, alias="voicemail-playback-announce-date-time-received"
    )
    voicemail_playback_sort_newest_to_oldest: str | None = Field(
        default=None, alias="voicemail-playback-sort-newest-to-oldest"
    )
    email_send_alert_data_storage_limit_reached_enabled: str | None = Field(
        default=None, alias="email-send-alert-data-storage-limit-reached-enabled"
    )
    email_send_alert_new_missed_call_enabled: str | None = Field(
        default=None, alias="email-send-alert-new-missed-call-enabled"
    )
    email_send_alert_new_voicemail_enabled: str | None = Field(
        default=None, alias="email-send-alert-new-voicemail-enabled"
    )
    email_send_alert_new_voicemail_behavior: str | None = Field(
        default=None, alias="email-send-alert-new-voicemail-behavior"
    )
    # Live-surfaced 2026-06-23 on abasupportservices.com: source had
    # the CC list as a bare integer (e.g. 211 — looks like a typo where
    # an operator entered an extension instead of an email address).
    # NetSapiens accepts and returns it as int. Coerce to str at DB
    # write via _stringify in preflight.py (same pattern as caller_id_*).
    email_send_alert_new_voicemail_cc_list_csv: str | int | None = Field(
        default=None, alias="email-send-alert-new-voicemail-cc-list-csv"
    )
    limits_max_data_storage_kilobytes: int | None = Field(
        default=None, alias="limits-max-data-storage-kilobytes"
    )


class AnswerRule(_NSModel):
    """A NetSapiens v2 answer rule from /domains/{d}/users/{ext}/answerrules.

    Six structured top-level fields (queryable). The 7 nested
    sub-objects (call-screening, do-not-disturb, forward-*,
    simultaneous-ring) are heterogeneous and carry mixed str|int
    ``parameters`` arrays; captured verbatim in raw_response JSONB
    via ``extra="allow"``. No structured Pydantic sub-modeling.
    """

    domain: str
    user: str
    source_time_frame_name: str = Field(alias="time-frame")
    is_active: bool = Field(alias="is-active")
    ordinal_priority: int = Field(alias="ordinal-priority")
    enabled: str | None = None


class AutoAttendant(_NSModel):
    """A NetSapiens v2 auto-attendant discovery record from
    /domains/{d}/autoattendants. 5 fields per probe 140.

    The recursive menu-tree at ``read_path`` is OUT OF SCOPE for 2-iii
    (Section 4 D2). Per Phase 2-iii.5 D1, ``read_path`` is captured
    verbatim for audit fidelity (Discipline 11) but is NOT used by the
    2-iii.5 capture chain to fetch the menu tree — the chain derives
    the URL from (source_user_ext, starting_prompt) instead. See
    ``AutoAttendantDetail`` for the menu-tree response shape.
    """

    attendant_name: str = Field(alias="attendant-name")
    source_user_ext: str = Field(alias="user")
    starting_prompt: str | None = Field(default=None, alias="starting-prompt")
    read_path: str | None = Field(default=None, alias="read-path")
    timeframes: list[str] = Field(default_factory=list)


class AutoAttendantAudio(_NSModel):
    """The ``audio`` block of an AA detail response (Phase 2-iii.5).

    Audiofile-shape per NETSAPIENS_API_SPEC.md §9.3. Fields mirror the
    probe Q2 response verbatim.

    ``file_size_kilobytes`` is VARCHAR-typed (preserves raw "256.14 KB"
    wire encoding per Section 1 D7 R2-L4); Phase 3 parses on demand.

    ``file_access_url`` contains a short-lived ``auth=`` token per
    Section 1 D10; captured verbatim for audit but treated as
    session-scoped only — Phase 3 re-fetches metadata for a fresh URL
    before binary download.
    """

    filename: str
    ordinal_order: int = Field(alias="ordinal-order")
    file_duration_seconds: float = Field(alias="file-duration-seconds")
    file_size_kilobytes: str | None = Field(default=None, alias="file-size-kilobytes")
    created_datetime: datetime | None = Field(default=None, alias="created-datetime")
    file_access_url: str = Field(alias="file-access-url")
    file_script_text: str | None = Field(default=None, alias="file-script-text")
    file_source: str | None = Field(default=None, alias="file-source")
    text_to_speech_voice_id: str | None = Field(default=None, alias="text-to-speech-voice-id")
    text_to_speech_language: str | None = Field(default=None, alias="text-to-speech-language")


class AutoAttendantOption(_NSModel):
    """One ``option-N`` entry from the ``auto-attendant`` block of an
    AA detail response (Phase 2-iii.5).

    ``destination_user`` is polymorphic per Section 1 D5:
      - User-ext string (e.g., ``"4000"``, ``"221"``) for to-user
        destinations
      - Literal sentinel ``"[*]"`` for SIP URI destinations (per D9 /
        Discipline 21 sentinel-detection — not a real user reference)

    Both routing fields are optional: live-surfaced on a new customer
    capture 2026-05-27 — NetSapiens returns ``option-N`` blocks with
    just a description (e.g., "AA designer placeholder") and no
    routing target set when the operator created the option in the
    designer UI but hasn't picked a destination yet. The migration
    writer treats absent routing as "unconfigured" and skips the
    option (operator configures by hand in the destination portal)."""

    description: str | None = None
    destination_application: str | None = Field(default=None, alias="destination-application")
    destination_user: str | None = Field(default=None, alias="destination-user")


class AutoAttendantDetail(_NSModel):
    """A NetSapiens v2 AA menu-tree node from
    ``/domains/{d}/users/{user}/autoattendants/{prompt}`` (Phase 2-iii.5).

    The wire shape nests behavior flags + options inside an
    ``"auto-attendant"`` JSON container (per probe Q2). This model
    FLATTENS that container's contents up to the top level per Section
    2 §2.0 Option A lock — matches the flat ORM column layout in
    ``PreflightAutoAttendantMenuNode`` and existing project Pydantic
    convention (Address, User, Domain are all flat).

    See ``_lift_auto_attendant_block`` validator below for the
    lift+filter mechanics. ``options`` is filtered to keys matching
    ``_OPTION_KEY_PATTERN`` per Section 1 D4 (star/pound keys excluded
    pending probe). The un-lifted wire shape lives in ``raw`` (captured
    by ``_NSModel._capture_raw``, which runs as a parent before-validator
    BEFORE the lift runs).
    """

    # Identity
    attendant_name: str = Field(alias="attendant-name")
    user: str
    starting_prompt: str = Field(alias="starting-prompt")
    time_frame: str | None = Field(default=None, alias="time-frame")

    # Sub-model: audio block (Q2 sibling of "auto-attendant")
    audio: AutoAttendantAudio

    # Flattened from "auto-attendant" block (5 behavior flags)
    flag_3digit_dial: str | None = Field(default=None, alias="3-digit-dial-by-extension")
    flag_4digit_dial: str | None = Field(default=None, alias="4-digit-dial-by-extension")
    flag_5digit_dial: str | None = Field(default=None, alias="5-digit-dial-by-extension")
    flag_no_key_press: str | None = Field(default=None, alias="no-key-press")
    flag_unassigned_key_press: str | None = Field(default=None, alias="unassigned-key-press")

    # Flattened from "auto-attendant" block; key-filtered per D4
    options: dict[str, AutoAttendantOption] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _capture_raw(cls, data: Any) -> Any:
        """Override ``_NSModel._capture_raw`` to do BOTH jobs in one
        validator:

        1. **Discipline 11 audit snapshot**: store the un-lifted wire
           shape in ``raw`` so audit consumers see the original
           container structure.
        2. **Section 2 §2.0 Option A flatten**: lift the
           ``"auto-attendant"`` container's contents to top level so
           the flat declared fields can resolve their aliases.

        Why one validator instead of two: Pydantic v2 runs
        ``mode="before"`` validators in child-first order, so a separate
        lift validator would run BEFORE ``_NSModel._capture_raw`` —
        causing ``raw`` to capture the already-lifted shape (the spec's
        ordering assumption was inverted). Shadowing the parent's
        ``_capture_raw`` here lets us snapshot first, transform second,
        in a single deterministic step.

        Lift mechanics: splits ``auto-attendant`` block's keys into:
          - ``^option-[0-9]+$`` keys → into the ``options`` dict
          - all other keys (behavior flags + any unknowns) → merged at
            top level (declared aliases resolve; unknowns land in
            ``model_extra`` via ``extra="allow"``)

        Non-dict inputs pass through unchanged.
        """
        if not isinstance(data, dict):
            return data

        # Snapshot the un-lifted wire shape FIRST (Discipline 11).
        original = dict(data)

        # Apply the lift if the container is present.
        block = data.get("auto-attendant")
        if isinstance(block, dict):
            merged = {k: v for k, v in data.items() if k != "auto-attendant"}
            options: dict[str, Any] = {}
            for key, value in block.items():
                if _OPTION_KEY_PATTERN.fullmatch(key):
                    options[key] = value
                else:
                    merged[key] = value
            merged["options"] = options
        else:
            merged = dict(data)

        # Preserve the un-lifted snapshot in ``raw``.
        merged["raw"] = original
        return merged


class CallQueue(_NSModel):
    """A NetSapiens v2 callqueue OR park from /domains/{d}/callqueues[/{ext}].

    Single class covering both variants per Section 4 D3.
    ``callqueue_dispatch_type`` is structural metadata (NOT a Pydantic
    Discriminator); Phase 3 dispatches queue-vs-park write paths on
    this column.

    List and detail endpoints have divergent field sets; all diverging
    fields declared Optional. Service layer merges via
    ``_call_queue_to_row`` per HANDOFF.md "Multi-endpoint merge into
    one row."
    """

    domain: str
    callqueue: str  # the extension (== source_callqueue_ext)
    description: str | None = None
    callqueue_dispatch_type: str | None = Field(default=None, alias="callqueue-dispatch-type")

    callqueue_calculate_statistics: str | None = Field(
        default=None, alias="callqueue-calculate-statistics"
    )
    callqueue_agent_auto_logout_after_missed: str | None = Field(
        default=None, alias="callqueue-agent-auto-logout-after-missed"
    )
    callqueue_agent_dispatch_timeout_seconds: int | None = Field(
        default=None, alias="callqueue-agent-dispatch-timeout-seconds"
    )
    callqueue_debug: str | None = Field(default=None, alias="callqueue-debug")
    callqueue_force_full_intro_playback: str | None = Field(
        default=None, alias="callqueue-force-full-intro-playback"
    )
    callqueue_max_callback_queueing_hours: int | None = Field(
        default=None, alias="callqueue-max-callback-queueing-hours"
    )
    callqueue_max_current_callers_to_accept_new_callers: int | None = Field(
        default=None, alias="callqueue-max-current-callers-to-accept-new-callers"
    )
    callqueue_max_current_wait_to_accept_new_callers_seconds: int | None = Field(
        default=None, alias="callqueue-max-current-wait-to-accept-new-callers-seconds"
    )
    callqueue_max_wait_timeout_minutes: int | None = Field(
        default=None, alias="callqueue-max-wait-timeout-minutes"
    )
    callqueue_require_available_agents_to_accept_new_callers: str | None = Field(
        default=None, alias="callqueue-require-available-agents-to-accept-new-callers"
    )
    callqueue_sms_enable: str | None = Field(default=None, alias="callqueue-sms-enable")
    site: str | None = None
    subscriber_group: str | None = None

    # Detail-endpoint only (🔴 compliance)
    recording_configuration: str | None = Field(default=None, alias="recording-configuration")

    # Queue-only (NULL on parks)
    callqueue_count_agents_total: int | None = Field(
        default=None, alias="callqueue-count-agents-total"
    )
    callqueue_sim_ring_1st_round: int | None = Field(
        default=None, alias="callqueue-sim-ring-1st-round"
    )
    callqueue_sim_ring_increment: int | None = Field(
        default=None, alias="callqueue-sim-ring-increment"
    )

    # List-endpoint runtime aggregates (NULL on detail records)
    agent_loggedin_count: int | None = None
    callqueue_count_agents_available: int | None = Field(
        default=None, alias="callqueue-count-agents-available"
    )
    active_queued_calls_total_current: int | None = Field(
        default=None, alias="active-queued-calls-total-current"
    )

    # Unknown shape — probe shows `null`, real-domain may be object.
    callqueue_source_match: Any | None = Field(default=None, alias="callqueue-source-match")


class CallQueueAgent(_NSModel):
    """A NetSapiens v2 queue-agent record from the bulk /domains/{d}/agents
    endpoint (per Section 4 D3).

    ``queue_list`` / ``queue_list_status`` are bulk-endpoint-only fields;
    Optional so the same model handles per-queue endpoint responses
    if a future capture path uses them.
    """

    domain: str
    callqueue: str  # the queue extension this agent belongs to
    callqueue_agent_id: str = Field(alias="callqueue-agent-id")  # SIP URI
    # Optional because NetSapiens v2 /agents returns mixed rows: real
    # agents (SIP users, have login-username) AND offnet entries
    # (external phone numbers in the queue's call list, no login-
    # username). Live-surfaced on prod by myvoip.mv 2026-05-24.
    login_username: str | None = Field(default=None, alias="login-username")

    name_first_name: str | None = Field(default=None, alias="name-first-name")
    name_last_name: str | None = Field(default=None, alias="name-last-name")
    name_full_name: str | None = Field(default=None, alias="name-full-name")
    ordinal_order: int | None = Field(default=None, alias="ordinal-order")

    callqueue_agent_availability_type: str | None = Field(
        default=None, alias="callqueue-agent-availability-type"
    )
    callqueue_agent_availability_for_dispatch: str | None = Field(
        default=None, alias="callqueue-agent-availability-for-dispatch"
    )
    callqueue_agent_wrap_up_allowance_seconds: int | None = Field(
        default=None, alias="callqueue-agent-wrap-up-allowance-seconds"
    )
    callqueue_agent_has_registered_devices: str | None = Field(
        default=None, alias="callqueue-agent-has-registered-devices"
    )
    callqueue_agent_dispatch_queue_priority_ordinal: int | None = Field(
        default=None, alias="callqueue-agent-dispatch-queue-priority-ordinal"
    )
    auto_ans: str | None = None

    # Bulk-endpoint-only summary (Optional). queue_list is polymorphic:
    # an int for a single-queue agent, a comma-separated string
    # ("2000,2001") for an agent in multiple queues — stringified at
    # the capture boundary (_agent_to_row).
    queue_list: int | str | None = None
    queue_list_status: str | None = None


# ----- Phase 2-iv: Device capture (phones + per-user devices) -----------------


class Phone(_NSModel):
    """A NetSapiens v2 phone master record from /domains/{d}/phones.

    Master inventory of physical phone provisioning records (probe 144
    shape, 72 source fields). 24 SIP URI slots enumerated explicitly
    per Section 4 C1 — no loops, no array fields.

    Decorated keys like
    ``device-provisioning-sip-uri-1-shared-line-enabled;private==no;shared==yes``
    land in the raw bag via ``extra="allow"`` (Discipline 17 / S1
    path a). Same for placeholder ``device25``..``device48`` fields,
    ``created-datetime``, ``last-modified-datetime``, and
    ``user-presence-status``.

    ``device_provisioning_mac_address`` is required at the structured
    level but Section 1 final lock makes the SQLAlchemy column nullable
    for future shape variation (Algo door phones, edge-case provisioning
    records). The API has been observed to always populate it; if
    upstream stops, validation here will surface the regression loudly.
    """

    domain: str
    device_provisioning_mac_address: str = Field(alias="device-provisioning-mac-address")

    device_provisioning_password: str | None = Field(
        default=None, alias="device-provisioning-password"
    )
    device_provisioning_username: str | None = Field(
        default=None, alias="device-provisioning-username"
    )
    device_provisioning_registration_core_server: str | None = Field(
        default=None, alias="device-provisioning-registration-core-server"
    )
    device_provisioning_sip_transport_protocol: str | None = Field(
        default=None, alias="device-provisioning-sip-transport-protocol"
    )
    device_models_brand_and_model: str | None = Field(
        default=None, alias="device-models-brand-and-model"
    )
    device_models_overrides_blob: str | None = Field(
        default=None, alias="device-models-overrides-blob"
    )
    device_sip_registration_state: str | None = Field(
        default=None, alias="device-sip-registration-state"
    )
    device_sip_registration_expires_datetime: str | None = Field(
        default=None, alias="device-sip-registration-expires-datetime"
    )
    device_provisioning_last_retrieved_datetime: str | None = Field(
        default=None, alias="device-provisioning-last-retrieved-datetime"
    )
    dir_inc: str | None = None
    notes: str | None = None
    global_one_time_pass: str | None = Field(default=None, alias="global-one-time-pass")
    reseller: str | None = None

    # SIP URI slots — 24 enumerated explicitly (C1 lock, no loops).
    device_provisioning_sip_uri_1: str | None = Field(
        default=None, alias="device-provisioning-sip-uri-1"
    )
    device_provisioning_sip_uri_2: str | None = Field(
        default=None, alias="device-provisioning-sip-uri-2"
    )
    device_provisioning_sip_uri_3: str | None = Field(
        default=None, alias="device-provisioning-sip-uri-3"
    )
    device_provisioning_sip_uri_4: str | None = Field(
        default=None, alias="device-provisioning-sip-uri-4"
    )
    device_provisioning_sip_uri_5: str | None = Field(
        default=None, alias="device-provisioning-sip-uri-5"
    )
    device_provisioning_sip_uri_6: str | None = Field(
        default=None, alias="device-provisioning-sip-uri-6"
    )
    device_provisioning_sip_uri_7: str | None = Field(
        default=None, alias="device-provisioning-sip-uri-7"
    )
    device_provisioning_sip_uri_8: str | None = Field(
        default=None, alias="device-provisioning-sip-uri-8"
    )
    device_provisioning_sip_uri_9: str | None = Field(
        default=None, alias="device-provisioning-sip-uri-9"
    )
    device_provisioning_sip_uri_10: str | None = Field(
        default=None, alias="device-provisioning-sip-uri-10"
    )
    device_provisioning_sip_uri_11: str | None = Field(
        default=None, alias="device-provisioning-sip-uri-11"
    )
    device_provisioning_sip_uri_12: str | None = Field(
        default=None, alias="device-provisioning-sip-uri-12"
    )
    device_provisioning_sip_uri_13: str | None = Field(
        default=None, alias="device-provisioning-sip-uri-13"
    )
    device_provisioning_sip_uri_14: str | None = Field(
        default=None, alias="device-provisioning-sip-uri-14"
    )
    device_provisioning_sip_uri_15: str | None = Field(
        default=None, alias="device-provisioning-sip-uri-15"
    )
    device_provisioning_sip_uri_16: str | None = Field(
        default=None, alias="device-provisioning-sip-uri-16"
    )
    device_provisioning_sip_uri_17: str | None = Field(
        default=None, alias="device-provisioning-sip-uri-17"
    )
    device_provisioning_sip_uri_18: str | None = Field(
        default=None, alias="device-provisioning-sip-uri-18"
    )
    device_provisioning_sip_uri_19: str | None = Field(
        default=None, alias="device-provisioning-sip-uri-19"
    )
    device_provisioning_sip_uri_20: str | None = Field(
        default=None, alias="device-provisioning-sip-uri-20"
    )
    device_provisioning_sip_uri_21: str | None = Field(
        default=None, alias="device-provisioning-sip-uri-21"
    )
    device_provisioning_sip_uri_22: str | None = Field(
        default=None, alias="device-provisioning-sip-uri-22"
    )
    device_provisioning_sip_uri_23: str | None = Field(
        default=None, alias="device-provisioning-sip-uri-23"
    )
    device_provisioning_sip_uri_24: str | None = Field(
        default=None, alias="device-provisioning-sip-uri-24"
    )


class UserDevice(_NSModel):
    """A NetSapiens v2 user-device record from /domains/{d}/users/{ext}/devices.

    Per-user endpoint capture (probe 147 shape, 41 source fields).
    ``device`` is the suffix-bearing identifier ("221c", "221a", "221i",
    "221") — uniqueness is per-user, not global.

    Polymorphic field per Phase 2-ii discipline:
      - caller_id_number_emergency (str | int | None)
    Service-layer ``_stringify`` coerces to TEXT at DB write.

    Runtime / observability fields (latency, registration timestamps,
    presence flags) intentionally live in the raw bag only — captured
    via ``extra="allow"`` but no structured columns. These vary call-to-
    call and add noise to structured queries.
    """

    domain: str
    user: str  # the parent extension; equals source_user_ext
    device: str  # the suffix-bearing identifier (e.g. "221c")

    login_username: str | None = Field(default=None, alias="login-username")
    name_full_name: str | None = Field(default=None, alias="name-full-name")

    device_provisioning_mac_address: str | None = Field(
        default=None, alias="device-provisioning-mac-address"
    )
    device_sip_registration_user_agent: str | None = Field(
        default=None, alias="device-sip-registration-user-agent"
    )
    device_sip_registration_state: str | None = Field(
        default=None, alias="device-sip-registration-state"
    )
    device_sip_registration_uri: str | None = Field(
        default=None, alias="device-sip-registration-uri"
    )
    device_provisioning_password: str | None = Field(
        default=None, alias="device-provisioning-password"
    )
    device_sip_registration_password: str | None = Field(
        default=None, alias="device-sip-registration-password"
    )
    emergency_address_id: str | None = Field(default=None, alias="emergency-address-id")
    emergency_address_source_ip_address: str | None = Field(
        default=None, alias="emergency-address-source-ip-address"
    )

    # Polymorphic (str | int | None) per Phase 2-ii.
    caller_id_number_emergency: str | int | None = Field(
        default=None, alias="caller-id-number-emergency"
    )

    # Integer
    device_provisioning_line: int | None = Field(default=None, alias="device-provisioning-line")

    # Secondary device fields
    device_provisioning_username: str | None = Field(
        default=None, alias="device-provisioning-username"
    )
    device_provisioning_registration_core_server: str | None = Field(
        default=None, alias="device-provisioning-registration-core-server"
    )
    device_provisioning_sip_transport_protocol: str | None = Field(
        default=None, alias="device-provisioning-sip-transport-protocol"
    )
    device_provisioning_overrides: str | None = Field(
        default=None, alias="device-provisioning-overrides"
    )
    device_models_model: str | None = Field(default=None, alias="device-models-model")
    device_level_call_recording_enabled: str | None = Field(
        default=None, alias="device-level-call-recording-enabled"
    )
    device_srtp_enabled: str | None = Field(default=None, alias="device-srtp-enabled")
    device_push_enabled: str | None = Field(default=None, alias="device-push-enabled")
    device_force_notify_new_voicemails_enabled: str | None = Field(
        default=None, alias="device-force-notify-new-voicemails-enabled"
    )
    auto_answer_enabled: str | None = Field(default=None, alias="auto-answer-enabled")
    core_server: str | None = Field(default=None, alias="core-server")
