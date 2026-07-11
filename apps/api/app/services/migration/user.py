"""Phase 3-MVP user writer per Section 1 §1.2.6.

WRITE_ORDER position 6. Creates the domain's subscribers on the
destination.

The orchestrator passes only ``is_destination_writable`` users
(the Phase 2-iii hint column — TOD users, auto-attendant system
users, and unknown service codes are filtered out upstream).

Idempotency (D4): users are addressed by extension, so read-first
is a direct ``GET /users/{ext}``. The destination keeps the source
extension (no rename), so the recorded destination id is the ext.

After create or skip, every user gets the default portal password
(``_DEFAULT_PORTAL_PASSWORD``) via a PUT — ``createuser`` does not
accept a password field. The password is set via ``pwd_hash``
(Atlantech-confirmed; see write_user for the live-finding context).
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.engine.netsapiens.client import NetSapiensClient
from app.engine.netsapiens.errors import NetSapiensNotFound
from app.engine.netsapiens.paths import user_detail_path, users_path
from app.models.preflight_user import PreflightUser
from app.services.migration._helpers import get_destination_id, record_mapping
from app.services.migration._warnings import emit_warning

# Default portal password assigned to all migrated users. Customers
# should be instructed to change it on first login. Phase 3-MVP:
# configurable per-migration in a future iteration.
_DEFAULT_PORTAL_PASSWORD = "Welcome1"


async def write_user(
    *,
    session: AsyncSession,
    migration_run_id: UUID,
    tenant_id: UUID,
    dest_domain: str,
    user: PreflightUser,
    destination_client: NetSapiensClient,
) -> tuple[str, str]:
    """Create (or skip) one destination user. Returns ``(ext, action)``."""
    ext = user.source_user_ext

    try:
        await destination_client._request_json("GET", user_detail_path(dest_domain, ext))
        action = "skipped_exists"
    except NetSapiensNotFound:
        payload: dict[str, object] = {
            "synchronous": "yes",
            "user": ext,
            "name-first-name": user.name_first_name or ext,
            "name-last-name": user.name_last_name or "User",
            # email-address is required; synthesize a domain-local
            # fallback for users the source captured without one.
            "email-address": user.email or f"{ext}@{dest_domain}",
            "user-scope": user.user_scope or "Basic User",
        }
        # Resolve the user's dial plan to its destination name.
        if user.dial_plan:
            dest_plan = await get_destination_id(
                session, migration_run_id, "dial_plan", user.dial_plan
            )
            if dest_plan:
                payload["dial-plan"] = dest_plan
        # emergency-address-id: live-surfaced 2026-06-02 on 4speedon50 —
        # the destination's portal E911 dropdown stayed unselected even
        # after we PUT the source id. The destination's address writer
        # accepts the source id as a hint but may allocate a NEW id
        # (address.py respects the dest's returned id in the mapping),
        # so the SOURCE id we were sending references nothing on the
        # destination. Look up the mapped destination id and fall back
        # to source only when the address writer didn't run (e.g.
        # capture-time orphan reference filtered upstream).
        dest_emergency_addr = None
        if user.emergency_address_id:
            dest_emergency_addr = (
                await get_destination_id(
                    session, migration_run_id, "address", user.emergency_address_id
                )
                or user.emergency_address_id
            )
        # All captured optional fields with a createuser counterpart.
        _optional = {
            "service-code": user.service_code,
            "department": user.department,
            "site": user.site,
            "language-token": user.language_token,
            "dial-policy": user.dial_policy,
            "time-zone": user.time_zone,
            "area-code": user.area_code,
            "caller-id-name": user.caller_id_name,
            "caller-id-number": user.caller_id_number,
            "caller-id-number-emergency": user.caller_id_number_emergency,
            "emergency-address-id": dest_emergency_addr,
            "recording-configuration": user.recording_configuration,
            "call-recordings-hide-from-others-enabled": (
                user.call_recordings_hide_from_others_enabled
            ),
            "voicemail-login-pin": user.voicemail_login_pin,
            "voicemail-enabled": user.voicemail_enabled,
            "voicemail-transcription-enabled": user.voicemail_transcription_enabled,
            "voicemail-greeting-index": user.voicemail_greeting_index,
            "voicemail-playback-announce-caller-id": user.voicemail_playback_announce_caller_id,
            # Name skew: dest field is "...datetime-received", column is "..._date_time_...".
            "voicemail-playback-announce-datetime-received": (
                user.voicemail_playback_announce_date_time_received
            ),
            "voicemail-playback-sort-newest-to-oldest": (
                user.voicemail_playback_sort_newest_to_oldest
            ),
            "email-send-alert-data-storage-limit-reached-enabled": (
                user.email_send_alert_data_storage_limit_reached_enabled
            ),
            "email-send-alert-new-missed-call-enabled": (
                user.email_send_alert_new_missed_call_enabled
            ),
            "email-send-alert-new-voicemail-enabled": user.email_send_alert_new_voicemail_enabled,
            "email-send-alert-new-voicemail-behavior": user.email_send_alert_new_voicemail_behavior,
            "email-send-alert-new-voicemail-cc-list-csv": (
                user.email_send_alert_new_voicemail_cc_list_csv
            ),
            "limits-max-data-storage-kilobytes": user.limits_max_data_storage_kilobytes,
        }
        for key, val in _optional.items():
            if val:
                payload[key] = val

        try:
            await destination_client._request_json(
                "POST", users_path(dest_domain), json_body=payload
            )
            action = "created"
        except NetSapiensNotFound:
            # NetSapiens v2 createuser quirk: with synchronous=yes the
            # endpoint returns 404 while actually creating the user.
            # Re-GET to verify — if the user is now visible, the 404
            # was spurious and we treat it as a successful create.
            # Live-surfaced on Atlantech myvoip 2026-05-24: failed
            # commit had POST 404 on user 101 but a follow-up GET
            # found user 101 on the destination. 12 of 37 source exts
            # were created the same way before the orchestrator
            # transaction rolled back.
            try:
                await destination_client._request_json("GET", user_detail_path(dest_domain, ext))
                action = "created"
            except NetSapiensNotFound:
                raise  # genuine failure — user really wasn't created

    # Set the portal login password on BOTH paths (create + skip) so
    # a re-run always (re)applies it. createuser does not accept the
    # password field; a PUT after does (live-confirmed).
    #
    # Field name (live-confirmed on Atlantech myvoip 2026-05-26):
    # ``pwd_hash``, NOT ``login-password``. NetSapiens's v2 docs use
    # the dashed form for many fields, but the password-set endpoint
    # is the underscored ``pwd_hash``; the dashed form is silently
    # accepted-and-ignored by the API (no 4xx, just no effect — the
    # user's account-status stays at "pwd reset"). The ``pwd_hash``
    # name also accepts plaintext per Atlantech operator confirmation
    # — NetSapiens hashes server-side.
    #
    # Operator note: writing the password via this field clears the
    # portal's "Password Required" banner; using ``login-password``
    # leaves the banner up despite the user being able to log in.
    await destination_client._request_json(
        "PUT",
        user_detail_path(dest_domain, ext),
        json_body={"pwd_hash": _DEFAULT_PORTAL_PASSWORD},
    )

    # Verify the password actually landed. The destination platform has
    # silently ignored password fields before (the original 'login-
    # password' regression on 2026-05-26 returned 2xx without applying);
    # if 'pwd_hash' regresses the same way, the only visible symptom is
    # users unable to log in. Re-GET and check account-status — a value
    # of "pwd reset" means the password was not applied. We warn rather
    # than fail so a single skewed user doesn't block the run, but the
    # warning lands in report.warnings for the operator to action.
    try:
        verify = await destination_client._request_json("GET", user_detail_path(dest_domain, ext))
        status = str(verify.get("account-status") or "").strip().lower()
        if status == "pwd reset":
            emit_warning(
                f"user {ext}: password PUT did not clear account-status "
                f"(still 'pwd reset') — the user CANNOT log in with the "
                f"default password. MANUAL ACTION: set the portal password "
                f"for {ext}@{dest_domain} via the destination NetSapiens portal."
            )
        # Emergency-address-id (E911): live-surfaced 2026-06-01 on
        # 4speedon50 — captured users with user.emergency_address_id set
        # landed with the portal's E911 dropdown unselected. Two layered
        # bugs:
        #   (a) the createuser POST silently drops emergency-address-id
        #       (same pattern as caller-id / area-code / email-send-*).
        #   (b) the address writer may have allocated a NEW destination
        #       id rather than replaying the source id, so the source
        #       value we'd send references nothing on the destination
        #       (live-surfaced 2026-06-02 even after the (a) PUT fix).
        # Fix: look up the destination address id via the mapping table
        # (address writer records src->dest), then PUT it explicitly and
        # re-verify. Per-device E911 inherits from user-level (device
        # writer omits emergency-address-id), so fixing it here fixes
        # the device dropdown too.
        if user.emergency_address_id:
            wanted_addr = (
                await get_destination_id(
                    session, migration_run_id, "address", user.emergency_address_id
                )
                or user.emergency_address_id
            )
            got_addr = verify.get("emergency-address-id")
            if str(got_addr or "") != str(wanted_addr):
                await destination_client._request_json(
                    "PUT",
                    user_detail_path(dest_domain, ext),
                    json_body={
                        "synchronous": "yes",
                        "emergency-address-id": wanted_addr,
                    },
                )
                reverify = await destination_client._request_json(
                    "GET", user_detail_path(dest_domain, ext)
                )
                if str(reverify.get("emergency-address-id") or "") != str(wanted_addr):
                    emit_warning(
                        f"user {ext}: emergency-address-id did not persist via PUT "
                        f"(wanted={wanted_addr!r}, source_id={user.emergency_address_id!r}, "
                        f"got={reverify.get('emergency-address-id')!r}). "
                        f"MANUAL ACTION: select the E911 address for {ext}@{dest_domain} "
                        f"in the destination portal."
                    )
    except NetSapiensNotFound:
        # Verify GET should always succeed (we just created or skipped-
        # exists this user). A 404 here means the destination lost the
        # record between our PUT and our verify — surface it loud.
        emit_warning(
            f"user {ext}: post-password verify GET returned 404 on "
            f"{dest_domain} — destination state is unexpected. "
            f"MANUAL ACTION: confirm the user exists and re-run migration."
        )

    await record_mapping(
        session,
        tenant_id=tenant_id,
        migration_run_id=migration_run_id,
        source_entity_type="user",
        source_entity_id=ext,
        destination_entity_id=ext,
        idempotency_action=action,
    )
    return ext, action
