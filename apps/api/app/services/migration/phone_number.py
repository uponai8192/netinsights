"""Phase 3-MVP phone-number writer per Section 1 §1.2.7.

WRITE_ORDER position 7. Creates the domain's inbound DIDs on the
destination. A NetSapiens phone number IS a dial rule (Spec §6.16) —
the create carries the DID plus its routing destination.

Idempotency (D4): DIDs are addressed by their e164 string, so
read-first is a direct ``GET /phonenumbers/{e164}``.

Capture-gap note: the Phase 2 ``preflight_phone_number`` structured
columns (``dest_user``) came back unpopulated for abc; the routing
destination is read from ``raw_response`` as a fallback. Banked in
HANDOFF.md.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.engine.netsapiens.client import NetSapiensClient
from app.engine.netsapiens.errors import NetSapiensError, NetSapiensNotFound
from app.engine.netsapiens.paths import phone_number_detail_path, phone_numbers_path
from app.models.preflight_phone_number import PreflightPhoneNumber
from app.services.migration._helpers import record_mapping


async def write_phone_number(
    *,
    session: AsyncSession,
    migration_run_id: UUID,
    tenant_id: UUID,
    dest_domain: str,
    phone_number: PreflightPhoneNumber,
    destination_client: NetSapiensClient,
) -> tuple[str, str]:
    """Create (or skip) one destination DID. Returns ``(e164, action)``."""
    e164 = phone_number.phonenumber
    raw = phone_number.raw_response or {}

    try:
        await destination_client._request_json("GET", phone_number_detail_path(dest_domain, e164))
        action = "skipped_exists"
    except NetSapiensNotFound:
        dest_user = (
            phone_number.dest_user or raw.get("dial-rule-translation-destination-user") or ""
        )
        payload: dict[str, object] = {
            "phonenumber": e164,
            "dial-rule-translation-destination-user": dest_user,
        }
        _optional = {
            "dial-rule-application": phone_number.dial_rule_application
            or raw.get("dial-rule-application"),
            "dial-rule-parameter": phone_number.dial_rule_parameter
            or raw.get("dial-rule-parameter"),
            "dial-rule-translation-destination-host": raw.get(
                "dial-rule-translation-destination-host"
            ),
            "dial-rule-description": phone_number.dial_rule_description
            or raw.get("dial-rule-description"),
            "enabled": phone_number.enable or raw.get("enabled"),
        }
        for key, val in _optional.items():
            if val:
                payload[key] = val

        try:
            await destination_client._request_json(
                "POST", phone_numbers_path(dest_domain), json_body=payload
            )
            action = "created"
        except NetSapiensError as e:
            # NetSapiens v2 treats phone numbers as platform-level
            # resources that get assigned to domains. The per-domain
            # GET above can return 404 even when the number exists on
            # the platform (assigned elsewhere, on the available pool,
            # or partial-created by a prior attempt's spurious-success
            # quirk — see write_user). The POST then returns 409
            # because the platform-level number is already taken.
            # Treat 409 as skipped_exists rather than fatal — the
            # number is on the destination platform, just possibly
            # not routed to our domain. Operator must verify routing
            # post-migration. Live-surfaced on Atlantech myvoip
            # 2026-05-24 after the c2581c9 user-writer recovery
            # let the migration progress to phone_number for the
            # first time on a partially-migrated destination.
            if getattr(e, "status_code", None) == 409:
                action = "skipped_exists"
            else:
                raise

    await record_mapping(
        session,
        tenant_id=tenant_id,
        migration_run_id=migration_run_id,
        source_entity_type="phone_number",
        source_entity_id=e164,
        destination_entity_id=e164,
        idempotency_action=action,
    )
    return e164, action
