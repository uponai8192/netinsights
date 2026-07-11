"""Preflight endpoints — start a capture run and read back results.

POST /api/preflight-runs    — start a new capture for a mapping
GET  /api/preflight-runs/{id} — fetch run + child rows

Tenant scoping comes from the auth dependency setting current_tenant_id_var.
Service-layer queries auto-filter via the do_orm_execute listener.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import require_role
from app.db.session import get_session
from app.db.tenant_context import current_tenant_id_var
from app.models.user import User
from app.services import preflight as preflight_service
from app.services.preflight import (
    PreflightMappingMisconfigured,
    PreflightMappingNotFound,
    PreflightRunCapture,
    create_pending_run,
)
from app.tasks.preflight import start_preflight_task

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/preflight-runs", tags=["preflight"])


# ----- request / response schemas --------------------------------------------


class StartPreflightRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mapping_id: UUID


class PreflightDomainSchema(BaseModel):
    """Sparse view of a captured domain. Raw response intentionally omitted —
    consumers can re-query the DB if they need the audit blob."""

    source_domain: str
    reseller: str | None = None
    description: str | None = None
    area_code: int | None = None
    caller_id_number: str | None = None
    caller_id_number_emergency: str | None = None
    time_zone: str | None = None
    dial_policy: str | None = None
    source_emergency_address_id: str | None = None


class PreflightAddressSchema(BaseModel):
    source_emergency_address_id: str
    # Phase 2-iv.2 D2: scope demoted to NULL on new captures; authoritative
    # scope lives in preflight_address_reference. Old captured runs retain
    # 'domain' or 'user' values.
    scope: str | None = None
    source_user_id: str | None = None
    is_domain_default: bool
    address_name: str | None = None
    caller_name: str | None = None
    address_line_1: str | None = None
    address_city: str | None = None
    address_state_province_abbreviation: str | None = None
    address_postal_code: str | None = None
    address_country_abbreviation: str | None = None
    address_formatted_pretty: str | None = None


class PreflightTimeFrameDaysOfWeekEntrySchema(BaseModel):
    """One row of a days-of-week time frame's schedule.

    Heavy schema (28 day-time-pair + 8 recurrence-* fields) — clients
    that only care about the summary should consult the parent
    ``PreflightTimeFrameSchema`` and skip these.
    """

    ordinal_order: int | None = None
    # 14 day-time-pair columns
    timeframe_weekly_sunday_begin_time_1: str | None = None
    timeframe_weekly_sunday_end_time_1: str | None = None
    timeframe_weekly_sunday_begin_time_2: str | None = None
    timeframe_weekly_sunday_end_time_2: str | None = None
    timeframe_weekly_monday_begin_time_1: str | None = None
    timeframe_weekly_monday_end_time_1: str | None = None
    timeframe_weekly_monday_begin_time_2: str | None = None
    timeframe_weekly_monday_end_time_2: str | None = None
    timeframe_weekly_tuesday_begin_time_1: str | None = None
    timeframe_weekly_tuesday_end_time_1: str | None = None
    timeframe_weekly_tuesday_begin_time_2: str | None = None
    timeframe_weekly_tuesday_end_time_2: str | None = None
    timeframe_weekly_wednesday_begin_time_1: str | None = None
    timeframe_weekly_wednesday_end_time_1: str | None = None
    timeframe_weekly_wednesday_begin_time_2: str | None = None
    timeframe_weekly_wednesday_end_time_2: str | None = None
    timeframe_weekly_thursday_begin_time_1: str | None = None
    timeframe_weekly_thursday_end_time_1: str | None = None
    timeframe_weekly_thursday_begin_time_2: str | None = None
    timeframe_weekly_thursday_end_time_2: str | None = None
    timeframe_weekly_friday_begin_time_1: str | None = None
    timeframe_weekly_friday_end_time_1: str | None = None
    timeframe_weekly_friday_begin_time_2: str | None = None
    timeframe_weekly_friday_end_time_2: str | None = None
    timeframe_weekly_saturday_begin_time_1: str | None = None
    timeframe_weekly_saturday_end_time_1: str | None = None
    timeframe_weekly_saturday_begin_time_2: str | None = None
    timeframe_weekly_saturday_end_time_2: str | None = None
    # 8 recurrence-* + expiry + observance
    timeframe_recurrence_begin_date: str | None = None
    timeframe_recurrence_type: str | None = None
    timeframe_recurrence_custom_interval_count: str | None = None
    timeframe_recurrence_custom_interval: str | None = None
    timeframe_recurrence_custom_interval_option: str | None = None
    timeframe_recurrence_end_option: str | None = None
    timeframe_recurrence_end_date: str | None = None
    timeframe_expiry_datetime: str | None = None
    timeframe_next_observance_datetime: list[Any] = []


class PreflightTimeFrameSchema(BaseModel):
    timeframe_name: str
    timeframe_type: str | None = None
    timeframe_id: str | None = None
    user: str | None = None
    end_on: str | None = None
    days_of_week_entries: list[PreflightTimeFrameDaysOfWeekEntrySchema]


class PreflightPhoneNumberSchema(BaseModel):
    phonenumber: str
    dest_user: str | None = None
    dest_type: str | None = None
    dial_policy: str | None = None
    dial_translation: str | None = None
    dial_rule_application: str | None = None
    dial_rule_parameter: str | None = None
    dial_rule_description: str | None = None
    enable: str | None = None
    notes: str | None = None


class PreflightDialRuleSchema(BaseModel):
    source_dialrule_id: str
    dial_plan: str | None = None
    dial_rule_description: str | None = None
    dial_rule_matching_from_user: str | None = None
    dial_rule_matching_request_user: str | None = None
    dial_rule_matching_to_user: str | None = None
    dial_rule_matching_to_host: str | None = None
    dial_rule_matching_to_uri: str | None = None
    dial_rule_application: str | None = None
    dial_rule_parameter: str | None = None
    dial_rule_translation_destination_user: str | None = None
    dial_rule_translation_destination_host: str | None = None
    dial_rule_translation_source_name: str | None = None
    dial_rule_translation_source_user: str | None = None
    dial_rule_translation_source_host: str | None = None
    dial_rule_responder: str | None = None
    priority: int | None = None
    time_frame: str | None = None
    enable: str | None = None


# ----- Phase 2-iii schemas ---------------------------------------------------


class PreflightUserSchema(BaseModel):
    """Sparse view of a captured user. answer_rules are surfaced at the
    top-level PreflightRunDetail collection per Section 6.1.3 — match
    the flat pattern used by call_queue_agents.
    """

    source_user_ext: str
    login_username: str
    classify_variant: str
    is_destination_writable: bool
    service_code: str | None = None
    name_first_name: str | None = None
    name_last_name: str | None = None
    user_scope: str | None = None
    department: str | None = None
    site: str | None = None
    time_zone: str | None = None
    area_code: int | None = None
    dial_plan: str | None = None
    dial_policy: str | None = None
    caller_id_name: str | None = None
    caller_id_number: str | None = None
    caller_id_number_emergency: str | None = None
    emergency_address_id: str | None = None
    emergency_address_source: str | None = None
    recording_configuration: str | None = None
    email: str | None = None
    voicemail_enabled: str | None = None
    voicemail_transcription_enabled: str | None = None


class PreflightUserAnswerRuleSchema(BaseModel):
    """Flat top-level collection; soft FK back to parent user via source_user_ext."""

    source_user_ext: str
    source_time_frame_name: str
    ordinal_priority: int
    is_active: bool
    enabled: str | None = None


class PreflightAutoAttendantSchema(BaseModel):
    attendant_name: str
    source_user_ext: str
    starting_prompt: str | None = None
    read_path: str | None = None
    timeframes: list[str]


class PreflightCallQueueSchema(BaseModel):
    source_callqueue_ext: str
    description: str | None = None
    callqueue_dispatch_type: str | None = None  # discriminator for Phase 3 + UI
    recording_configuration: str | None = None  # 🔴 load-bearing
    callqueue_calculate_statistics: str | None = None
    callqueue_count_agents_total: int | None = None
    callqueue_agent_dispatch_timeout_seconds: int | None = None
    callqueue_max_wait_timeout_minutes: int | None = None
    callqueue_sms_enable: str | None = None
    site: str | None = None
    subscriber_group: str | None = None


class PreflightCallQueueAgentSchema(BaseModel):
    source_callqueue_ext: str
    callqueue_agent_id: str
    # Nullable per migration 022 — offnet queue entries have no
    # login-username. See PreflightCallQueueAgent ORM model for the
    # full rationale.
    login_username: str | None = None
    name_full_name: str | None = None
    ordinal_order: int | None = None
    callqueue_agent_availability_type: str | None = None
    callqueue_agent_availability_for_dispatch: str | None = None
    callqueue_agent_has_registered_devices: str | None = None
    callqueue_agent_dispatch_queue_priority_ordinal: int | None = None
    auto_ans: str | None = None
    # Migration 019 changed the DB column from int to str because an
    # agent assigned to multiple queues returns a comma-separated value
    # ('2000,2001'). The API schema must match — a single-queue agent
    # still gets a plain '2000' string here. Surfaced live on prod by
    # 1stclasscontractingny.com (commit 9b609ae area).
    queue_list: str | None = None
    queue_list_status: str | None = None


# Phase 2-iv additions
class PreflightPhoneSchema(BaseModel):
    """API view of preflight_phone. Encryption envelope bytes
    (encrypted, iv, auth_tag, dek) are NEVER exposed. Only the
    ``device_provisioning_password_present`` boolean surfaces so
    callers know whether a credential exists, without decrypting it.

    All 24 SIP URI slots exposed (Section 5 R6 — Phase 3 needs
    slot-number-to-content mapping preserved; UI filters nulls).
    """

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    source_domain: str
    device_provisioning_mac_address: str | None
    device_provisioning_username: str | None
    device_provisioning_registration_core_server: str | None
    device_provisioning_sip_transport_protocol: str | None
    device_models_brand_and_model: str | None

    # 24 SIP URI slots enumerated explicitly (C1).
    device_provisioning_sip_uri_1: str | None
    device_provisioning_sip_uri_2: str | None
    device_provisioning_sip_uri_3: str | None
    device_provisioning_sip_uri_4: str | None
    device_provisioning_sip_uri_5: str | None
    device_provisioning_sip_uri_6: str | None
    device_provisioning_sip_uri_7: str | None
    device_provisioning_sip_uri_8: str | None
    device_provisioning_sip_uri_9: str | None
    device_provisioning_sip_uri_10: str | None
    device_provisioning_sip_uri_11: str | None
    device_provisioning_sip_uri_12: str | None
    device_provisioning_sip_uri_13: str | None
    device_provisioning_sip_uri_14: str | None
    device_provisioning_sip_uri_15: str | None
    device_provisioning_sip_uri_16: str | None
    device_provisioning_sip_uri_17: str | None
    device_provisioning_sip_uri_18: str | None
    device_provisioning_sip_uri_19: str | None
    device_provisioning_sip_uri_20: str | None
    device_provisioning_sip_uri_21: str | None
    device_provisioning_sip_uri_22: str | None
    device_provisioning_sip_uri_23: str | None
    device_provisioning_sip_uri_24: str | None

    device_models_overrides_blob: str | None
    device_sip_registration_state: str | None
    device_sip_registration_expires_datetime: str | None
    device_provisioning_last_retrieved_datetime: str | None
    dir_inc: str | None
    notes: str | None
    global_one_time_pass: str | None
    reseller: str | None

    # Only the boolean is exposed. encrypted_dek + per-field encrypted/
    # iv/auth_tag bytes are deliberately omitted (security boundary).
    device_provisioning_password_present: bool

    captured_at: datetime
    created_at: datetime
    updated_at: datetime


class PreflightUserDeviceSchema(BaseModel):
    """API view of preflight_user_device. Same encryption-stripping
    discipline as PreflightPhoneSchema. classify_endpoint_type and
    is_destination_writable are the Phase 3 dispatch surface.

    Soft FK back to parent user via source_user_ext (matches 2-iii
    flat-collection pattern for answer_rules + call_queue_agents).
    """

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    source_domain: str
    source_user_ext: str
    device: str
    login_username: str | None
    name_full_name: str | None

    classify_endpoint_type: str
    is_destination_writable: bool

    device_provisioning_mac_address: str | None
    device_sip_registration_user_agent: str | None
    device_sip_registration_state: str | None
    device_sip_registration_uri: str | None
    emergency_address_id: str | None
    caller_id_number_emergency: str | None

    device_provisioning_line: int | None
    device_provisioning_username: str | None
    device_provisioning_registration_core_server: str | None
    device_provisioning_sip_transport_protocol: str | None
    device_provisioning_overrides: str | None
    device_models_model: str | None
    device_level_call_recording_enabled: str | None
    device_srtp_enabled: str | None
    device_push_enabled: str | None
    device_force_notify_new_voicemails_enabled: str | None
    auto_answer_enabled: str | None
    core_server: str | None
    emergency_address_source_ip_address: str | None

    # _present booleans only. encrypted_dek + per-field encrypted/iv/
    # auth_tag bytes for both secret fields are deliberately omitted.
    device_provisioning_password_present: bool
    device_sip_registration_password_present: bool

    captured_at: datetime
    created_at: datetime
    updated_at: datetime


class PreflightAutoAttendantMenuNodeSchema(BaseModel):
    """API view of preflight_auto_attendant_menu_node (Phase 2-iii.5).

    Consumer-facing exposure of one node in a captured AA menu tree.
    Per Section 4 §4.1 LOCKED, 25 of 30 ORM columns are exposed.
    Omitted (denormalized FKs + audit blob + audit timestamp):
      - tenant_id, preflight_run_id, preflight_domain_id
      - raw_response
      - captured_at

    Tree linkage: every non-root node carries
    ``parent_auto_attendant_menu_node_id`` + ``parent_option_key``
    per Section 1 D7 tree-reconstruction contract. Phase 3
    reconstructs trees from these columns alone — no raw_response
    parsing required.

    Join key: ``preflight_auto_attendant_id`` maps to one entry in
    the parallel ``auto_attendants`` collection on the same response.

    ``options`` shape per Section 1 D11:
      - "to-user": leaf; destination-user is the routed user ext
      - SIP URI literals: leaf; destination-user is "[*]" sentinel
      - "to-attendant": recursion trigger (provisional per D11)
      - Unknown values: leaf with AA_OPTION_UNKNOWN_DESTINATION warning

    ``audio_file_access_url`` is session-scoped per Section 1 D10;
    Phase 3 must re-fetch detail for a fresh URL before binary
    download.
    """

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    preflight_auto_attendant_id: UUID
    parent_auto_attendant_menu_node_id: UUID | None
    parent_option_key: str | None
    source_user_ext: str
    prompt_id: str
    time_frame: str | None
    depth: int
    flag_3digit_dial: str | None
    flag_4digit_dial: str | None
    flag_5digit_dial: str | None
    flag_no_key_press: str | None
    flag_unassigned_key_press: str | None
    audio_filename: str | None
    audio_duration_seconds: float | None
    audio_size_kilobytes: str | None
    audio_created_at: datetime | None
    audio_file_access_url: str | None
    audio_script_text: str | None
    audio_source: str | None
    tts_voice_id: str | None
    tts_language: str | None
    options: dict[str, Any] = Field(default_factory=dict)

    created_at: datetime
    updated_at: datetime


class PreflightAddressReferenceSchema(BaseModel):
    """API view of preflight_address_reference (Phase 2-iv.2).

    Scope-derived reference per captured preflight_address. One
    preflight_address can have N reference rows: e.g., the same E911
    address shared by a user and two of their devices yields 3
    reference rows (one user-scope, two device-scope).

    preflight_address_id joins back to the canonical address payload
    in the same response's ``addresses`` collection.

    Per Section 1 D4, each reference_scope corresponds to a specific
    referencing_entity_type and determines which of (source_user_ext,
    source_device_id) are non-null. See
    ``app.models.preflight_address_reference.PreflightAddressReference``
    for the canonical D4 row-shape contract.

    No encryption envelope exists on this table — pure derived metadata.
    """

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    preflight_address_id: UUID
    source_emergency_address_id: str
    reference_scope: str
    referencing_entity_type: str
    source_user_ext: str | None
    source_device_id: str | None

    created_at: datetime
    updated_at: datetime


class PreflightRunDetail(BaseModel):
    id: UUID
    status: str
    created_at: datetime
    completed_at: datetime | None
    # ``error_message`` is for fatal failures (run could not complete).
    # ``warnings`` is for non-fatal anomalies in the locked Phase 2-iii
    # shape (warning_code/severity/entity_type/entity_id/message/raw_response).
    error_message: str | None
    warnings: list[dict[str, Any]]
    domain: PreflightDomainSchema | None
    addresses: list[PreflightAddressSchema]
    time_frames: list[PreflightTimeFrameSchema]
    phone_numbers: list[PreflightPhoneNumberSchema]
    dial_rules: list[PreflightDialRuleSchema]
    # Phase 2-iii additions
    users: list[PreflightUserSchema]
    answer_rules: list[PreflightUserAnswerRuleSchema]  # flat top-level per Section 6.1.3
    auto_attendants: list[PreflightAutoAttendantSchema]
    call_queues: list[PreflightCallQueueSchema]
    call_queue_agents: list[PreflightCallQueueAgentSchema]
    # Phase 2-iv additions (flat top-level per the 2-iii precedent)
    phones: list[PreflightPhoneSchema] = Field(default_factory=list)
    user_devices: list[PreflightUserDeviceSchema] = Field(default_factory=list)
    # Phase 2-iv.2 addition
    address_references: list[PreflightAddressReferenceSchema] = Field(default_factory=list)
    # Phase 2-iii.5 addition (chronologically after 2-iv.2 on main)
    auto_attendant_menu_nodes: list[PreflightAutoAttendantMenuNodeSchema] = Field(
        default_factory=list
    )


def _detail_from_capture(capture: PreflightRunCapture) -> PreflightRunDetail:
    """Translate a PreflightRunCapture dataclass to the API response model."""
    run = capture.run
    assert run is not None, "router callers must check capture.run before calling"
    domain = capture.domain

    entries_by_frame: dict[UUID, list] = defaultdict(list)
    for entry in capture.days_of_week_entries:
        entries_by_frame[entry.preflight_time_frame_id].append(entry)

    return PreflightRunDetail(
        id=run.id,
        status=run.status,
        created_at=run.created_at,
        completed_at=run.completed_at,
        error_message=run.error_message,
        warnings=list(run.warnings or []),
        domain=PreflightDomainSchema(
            source_domain=domain.source_domain,
            reseller=domain.reseller,
            description=domain.description,
            area_code=domain.area_code,
            caller_id_number=domain.caller_id_number,
            caller_id_number_emergency=domain.caller_id_number_emergency,
            time_zone=domain.time_zone,
            dial_policy=domain.dial_policy,
            source_emergency_address_id=domain.source_emergency_address_id,
        )
        if domain is not None
        else None,
        addresses=[
            PreflightAddressSchema(
                source_emergency_address_id=a.source_emergency_address_id,
                scope=a.scope,
                source_user_id=a.source_user_id,
                is_domain_default=a.is_domain_default,
                address_name=a.address_name,
                caller_name=a.caller_name,
                address_line_1=a.address_line_1,
                address_city=a.address_city,
                address_state_province_abbreviation=a.address_state_province_abbreviation,
                address_postal_code=a.address_postal_code,
                address_country_abbreviation=a.address_country_abbreviation,
                address_formatted_pretty=a.address_formatted_pretty,
            )
            for a in capture.addresses
        ],
        time_frames=[
            PreflightTimeFrameSchema(
                timeframe_name=tf.timeframe_name,
                timeframe_type=tf.timeframe_type,
                timeframe_id=tf.timeframe_id,
                user=tf.user,
                end_on=tf.end_on,
                days_of_week_entries=[
                    PreflightTimeFrameDaysOfWeekEntrySchema(
                        ordinal_order=e.ordinal_order,
                        timeframe_weekly_sunday_begin_time_1=e.timeframe_weekly_sunday_begin_time_1,
                        timeframe_weekly_sunday_end_time_1=e.timeframe_weekly_sunday_end_time_1,
                        timeframe_weekly_sunday_begin_time_2=e.timeframe_weekly_sunday_begin_time_2,
                        timeframe_weekly_sunday_end_time_2=e.timeframe_weekly_sunday_end_time_2,
                        timeframe_weekly_monday_begin_time_1=e.timeframe_weekly_monday_begin_time_1,
                        timeframe_weekly_monday_end_time_1=e.timeframe_weekly_monday_end_time_1,
                        timeframe_weekly_monday_begin_time_2=e.timeframe_weekly_monday_begin_time_2,
                        timeframe_weekly_monday_end_time_2=e.timeframe_weekly_monday_end_time_2,
                        timeframe_weekly_tuesday_begin_time_1=e.timeframe_weekly_tuesday_begin_time_1,
                        timeframe_weekly_tuesday_end_time_1=e.timeframe_weekly_tuesday_end_time_1,
                        timeframe_weekly_tuesday_begin_time_2=e.timeframe_weekly_tuesday_begin_time_2,
                        timeframe_weekly_tuesday_end_time_2=e.timeframe_weekly_tuesday_end_time_2,
                        timeframe_weekly_wednesday_begin_time_1=e.timeframe_weekly_wednesday_begin_time_1,
                        timeframe_weekly_wednesday_end_time_1=e.timeframe_weekly_wednesday_end_time_1,
                        timeframe_weekly_wednesday_begin_time_2=e.timeframe_weekly_wednesday_begin_time_2,
                        timeframe_weekly_wednesday_end_time_2=e.timeframe_weekly_wednesday_end_time_2,
                        timeframe_weekly_thursday_begin_time_1=e.timeframe_weekly_thursday_begin_time_1,
                        timeframe_weekly_thursday_end_time_1=e.timeframe_weekly_thursday_end_time_1,
                        timeframe_weekly_thursday_begin_time_2=e.timeframe_weekly_thursday_begin_time_2,
                        timeframe_weekly_thursday_end_time_2=e.timeframe_weekly_thursday_end_time_2,
                        timeframe_weekly_friday_begin_time_1=e.timeframe_weekly_friday_begin_time_1,
                        timeframe_weekly_friday_end_time_1=e.timeframe_weekly_friday_end_time_1,
                        timeframe_weekly_friday_begin_time_2=e.timeframe_weekly_friday_begin_time_2,
                        timeframe_weekly_friday_end_time_2=e.timeframe_weekly_friday_end_time_2,
                        timeframe_weekly_saturday_begin_time_1=e.timeframe_weekly_saturday_begin_time_1,
                        timeframe_weekly_saturday_end_time_1=e.timeframe_weekly_saturday_end_time_1,
                        timeframe_weekly_saturday_begin_time_2=e.timeframe_weekly_saturday_begin_time_2,
                        timeframe_weekly_saturday_end_time_2=e.timeframe_weekly_saturday_end_time_2,
                        timeframe_recurrence_begin_date=e.timeframe_recurrence_begin_date,
                        timeframe_recurrence_type=e.timeframe_recurrence_type,
                        timeframe_recurrence_custom_interval_count=e.timeframe_recurrence_custom_interval_count,
                        timeframe_recurrence_custom_interval=e.timeframe_recurrence_custom_interval,
                        timeframe_recurrence_custom_interval_option=e.timeframe_recurrence_custom_interval_option,
                        timeframe_recurrence_end_option=e.timeframe_recurrence_end_option,
                        timeframe_recurrence_end_date=e.timeframe_recurrence_end_date,
                        timeframe_expiry_datetime=e.timeframe_expiry_datetime,
                        timeframe_next_observance_datetime=list(
                            e.timeframe_next_observance_datetime or []
                        ),
                    )
                    for e in entries_by_frame.get(tf.id, [])
                ],
            )
            for tf in capture.time_frames
        ],
        phone_numbers=[
            PreflightPhoneNumberSchema(
                phonenumber=p.phonenumber,
                dest_user=p.dest_user,
                dest_type=p.dest_type,
                dial_policy=p.dial_policy,
                dial_translation=p.dial_translation,
                dial_rule_application=p.dial_rule_application,
                dial_rule_parameter=p.dial_rule_parameter,
                dial_rule_description=p.dial_rule_description,
                enable=p.enable,
                notes=p.notes,
            )
            for p in capture.phone_numbers
        ],
        dial_rules=[
            PreflightDialRuleSchema(
                source_dialrule_id=d.source_dialrule_id,
                dial_plan=d.dial_plan,
                dial_rule_description=d.dial_rule_description,
                dial_rule_matching_from_user=d.dial_rule_matching_from_user,
                dial_rule_matching_request_user=d.dial_rule_matching_request_user,
                dial_rule_matching_to_user=d.dial_rule_matching_to_user,
                dial_rule_matching_to_host=d.dial_rule_matching_to_host,
                dial_rule_matching_to_uri=d.dial_rule_matching_to_uri,
                dial_rule_application=d.dial_rule_application,
                dial_rule_parameter=d.dial_rule_parameter,
                dial_rule_translation_destination_user=d.dial_rule_translation_destination_user,
                dial_rule_translation_destination_host=d.dial_rule_translation_destination_host,
                dial_rule_translation_source_name=d.dial_rule_translation_source_name,
                dial_rule_translation_source_user=d.dial_rule_translation_source_user,
                dial_rule_translation_source_host=d.dial_rule_translation_source_host,
                dial_rule_responder=d.dial_rule_responder,
                priority=d.priority,
                time_frame=d.time_frame,
                enable=d.enable,
            )
            for d in capture.dial_rules
        ],
        # Phase 2-iii collections
        users=[
            PreflightUserSchema(
                source_user_ext=u.source_user_ext,
                login_username=u.login_username,
                classify_variant=u.classify_variant,
                is_destination_writable=u.is_destination_writable,
                service_code=u.service_code,
                name_first_name=u.name_first_name,
                name_last_name=u.name_last_name,
                user_scope=u.user_scope,
                department=u.department,
                site=u.site,
                time_zone=u.time_zone,
                area_code=u.area_code,
                dial_plan=u.dial_plan,
                dial_policy=u.dial_policy,
                caller_id_name=u.caller_id_name,
                caller_id_number=u.caller_id_number,
                caller_id_number_emergency=u.caller_id_number_emergency,
                emergency_address_id=u.emergency_address_id,
                emergency_address_source=u.emergency_address_source,
                recording_configuration=u.recording_configuration,
                email=u.email,
                voicemail_enabled=u.voicemail_enabled,
                voicemail_transcription_enabled=u.voicemail_transcription_enabled,
            )
            for u in capture.users
        ],
        answer_rules=[
            PreflightUserAnswerRuleSchema(
                source_user_ext=ar.source_user_ext,
                source_time_frame_name=ar.source_time_frame_name,
                ordinal_priority=ar.ordinal_priority,
                is_active=ar.is_active,
                enabled=ar.enabled,
            )
            for ar in capture.user_answer_rules
        ],
        auto_attendants=[
            PreflightAutoAttendantSchema(
                attendant_name=aa.attendant_name,
                source_user_ext=aa.source_user_ext,
                starting_prompt=aa.starting_prompt,
                read_path=aa.read_path,
                timeframes=list(aa.timeframes or []),
            )
            for aa in capture.auto_attendants
        ],
        call_queues=[
            PreflightCallQueueSchema(
                source_callqueue_ext=cq.source_callqueue_ext,
                description=cq.description,
                callqueue_dispatch_type=cq.callqueue_dispatch_type,
                recording_configuration=cq.recording_configuration,
                callqueue_calculate_statistics=cq.callqueue_calculate_statistics,
                callqueue_count_agents_total=cq.callqueue_count_agents_total,
                callqueue_agent_dispatch_timeout_seconds=cq.callqueue_agent_dispatch_timeout_seconds,
                callqueue_max_wait_timeout_minutes=cq.callqueue_max_wait_timeout_minutes,
                callqueue_sms_enable=cq.callqueue_sms_enable,
                site=cq.site,
                subscriber_group=cq.subscriber_group,
            )
            for cq in capture.call_queues
        ],
        call_queue_agents=[
            PreflightCallQueueAgentSchema(
                source_callqueue_ext=a.source_callqueue_ext,
                callqueue_agent_id=a.callqueue_agent_id,
                login_username=a.login_username,
                name_full_name=a.name_full_name,
                ordinal_order=a.ordinal_order,
                callqueue_agent_availability_type=a.callqueue_agent_availability_type,
                callqueue_agent_availability_for_dispatch=a.callqueue_agent_availability_for_dispatch,
                callqueue_agent_has_registered_devices=a.callqueue_agent_has_registered_devices,
                callqueue_agent_dispatch_queue_priority_ordinal=a.callqueue_agent_dispatch_queue_priority_ordinal,
                auto_ans=a.auto_ans,
                queue_list=a.queue_list,
                queue_list_status=a.queue_list_status,
            )
            for a in capture.call_queue_agents
        ],
        # Phase 2-iv collections. from_attributes=True on these schemas
        # lets model_validate read directly off the SQLAlchemy ORM rows
        # without per-field enumeration.
        phones=[PreflightPhoneSchema.model_validate(p) for p in capture.phones],
        user_devices=[PreflightUserDeviceSchema.model_validate(d) for d in capture.user_devices],
        # capture.address_references arrives pre-sorted by
        # (preflight_address_id, reference_scope) per §3.7's ORDER BY
        # — no additional client-side sort needed.
        address_references=[
            PreflightAddressReferenceSchema.model_validate(ref)
            for ref in capture.address_references
        ],
        # capture.auto_attendant_menu_nodes arrives pre-sorted by
        # (preflight_auto_attendant_id, depth, parent_option_key) per
        # §3.6.2's ORDER BY — no client-side sort needed. Tree
        # reconstruction reads in this order to walk top-down per AA.
        auto_attendant_menu_nodes=[
            PreflightAutoAttendantMenuNodeSchema.model_validate(node)
            for node in capture.auto_attendant_menu_nodes
        ],
    )


# ----- routes -----------------------------------------------------------------


class PreflightRunAccepted(BaseModel):
    """Minimal 202 response: enough for the client to poll GET /{run_id}."""

    run_id: UUID
    status: str = "pending"


@router.post(
    "",
    response_model=PreflightRunAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def start_preflight_endpoint(
    body: StartPreflightRequest,
    _user: User = Depends(require_role("tenant_user")),
    session: AsyncSession = Depends(get_session),
) -> PreflightRunAccepted:
    """Enqueue a preflight capture for a mapping.

    Creates a *pending* PreflightRun row, commits it, then enqueues
    ``start_preflight_task`` via Celery.  The run's status transitions
    (pending → running → completed/failed) are visible via the GET
    endpoint once the worker picks up the task.
    """
    try:
        run = await create_pending_run(session, mapping_id=body.mapping_id)
    except PreflightMappingNotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except PreflightMappingMisconfigured as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc

    await session.commit()
    tenant_id = current_tenant_id_var.get()
    try:
        start_preflight_task.delay(str(run.id), str(tenant_id))
    except Exception:
        # Broker unavailable or (in eager-mode tests) task raised —
        # either way the run row is persisted; the worker / retry
        # mechanism will pick it up.  Never surface task-execution
        # errors as HTTP 5xx from the enqueue endpoint.
        log.exception("preflight task enqueue error run_id=%s", run.id)
    return PreflightRunAccepted(run_id=run.id)


class PreflightRunSummary(BaseModel):
    """List-view row — no per-entity child collections (kept light for
    the per-mapping history list + the migration trigger picker)."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    mapping_id: UUID
    status: str
    error_message: str | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime


@router.get("", response_model=list[PreflightRunSummary])
async def list_preflight_endpoint(
    mapping_id: UUID | None = None,
    _user: User = Depends(require_role("tenant_user")),
    session: AsyncSession = Depends(get_session),
) -> list[PreflightRunSummary]:
    """List preflight runs visible to this tenant.

    Optional ``mapping_id`` query param scopes to a single mapping —
    used by the portal's migration-trigger UX to find the most-recent
    completed capture for a mapping. Most recent first.
    """
    from sqlalchemy import select

    from app.models.preflight_run import PreflightRun

    stmt = select(PreflightRun).order_by(PreflightRun.created_at.desc())
    if mapping_id is not None:
        stmt = stmt.where(PreflightRun.mapping_id == mapping_id)
    rows = (await session.scalars(stmt)).all()
    return [PreflightRunSummary.model_validate(r) for r in rows]


@router.get("/{run_id}", response_model=PreflightRunDetail)
async def get_preflight_endpoint(
    run_id: UUID,
    _user: User = Depends(require_role("tenant_user")),
    session: AsyncSession = Depends(get_session),
) -> PreflightRunDetail:
    capture = await preflight_service.get_run_with_details(session, run_id)
    if capture.run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Preflight run not found")
    return _detail_from_capture(capture)
