"""Post-WRITE_ORDER existence validation.

Answers the question the migration_run report cannot: "did what we
wrote actually stick on destination?" The writers verify at write-time
(PUT → re-GET → diff fields), which catches in-flight silent drops on
configurable fields. This step catches what the writers can't:

  - Entities the destination accepted at write-time but later stripped
    (reseller-policy enforcement runs on a different cadence than the
    write API).
  - Eventual-consistency lag where the bulk list endpoint hadn't
    converged by the time the writer's verify ran but the entity
    itself was actually created.
  - Ghost / lock failures we don't currently warn on.

Source of truth for "should be there" is ``migration_id_mapping`` (what
this run actually recorded writing), NOT the source platform — re-pulling
source data would double load and introduce drift to answer a different
question (source/dest reconciliation, which the operator isn't asking).

V1 scope: EXISTENCE only, not field fidelity. Reseller-locked / portal-
JWT-recovered fields are intentionally not field-checked here — that
knowledge already lives in the writers and the writer-side verify is
the right place for it. Adding field validation here would re-derive
that knowledge and drift out of sync the first time a writer changes.

Re-runnable via the orchestrator on completion and via the dedicated
``/api/migration-runs/{id}/validate`` re-validate route.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.engine.netsapiens.client import NetSapiensClient
from app.engine.netsapiens.paths import (
    NS_API_BASE,
    addresses_path,
    agents_path,
    auto_attendants_path,
    call_queues_path,
    dial_rules_path,
    domain_path,
    phone_numbers_path,
    time_frames_path,
    user_answer_rules_path,
    user_devices_path,
    users_path,
)
from app.models.migration_id_mapping import MigrationIdMapping
from app.services.migration._helpers import extract_list

log = logging.getLogger(__name__)

# How long to wait before re-checking absent entities. Atlantech's
# bulk list endpoints occasionally lag a few seconds behind their own
# writes, so a single retry covers the common case without turning
# every silent-drop into a 30-second wait.
DEFAULT_RETRY_WINDOW_S: float = 5.0

# Entity types we intentionally don't validate here (yet):
#   voicemail_greeting — dest_id == user_ext, so existence is implied
#                        by user validation; the audio bytes aren't
#                        list-endpoint-visible.
#   aa_menu_node       — sub-resource of auto_attendant, no flat list.
#   audio_prompt       — sub-resource of auto_attendant.
UNSUPPORTED_ENTITY_TYPES: frozenset[str] = frozenset(
    {"voicemail_greeting", "aa_menu_node", "audio_prompt"}
)


# ---------------------------------------------------------------------------
# Per-entity-type validators — each returns the set of dest_entity_ids
# currently present on destination for that entity type.
#
# Domain-level fetchers (one HTTP call per entity type): cheap.
# Per-parent fetchers (one HTTP call per parent): also cheap at our
# scale (15rps cap, typically <30 parents per domain) — typically 1-2s.
# ---------------------------------------------------------------------------


async def _fetch_domain_present(
    client: NetSapiensClient, dest_domain: str, _user_exts: set[str], _queue_exts: set[str]
) -> set[str]:
    # The orchestrator hit /domains/{d} thousands of times to get here,
    # so it exists. We still verify so a manual re-validate after a
    # destination-side domain delete catches it.
    try:
        await client._request_json("GET", domain_path(dest_domain))
        return {dest_domain}
    except Exception:
        return set()


async def _fetch_users_present(
    client: NetSapiensClient, dest_domain: str, _user_exts: set[str], _queue_exts: set[str]
) -> set[str]:
    body = await client._request_json("GET", users_path(dest_domain))
    return {str(item.get("user")) for item in extract_list(body, "users") if item.get("user")}


async def _fetch_addresses_present(
    client: NetSapiensClient, dest_domain: str, _user_exts: set[str], _queue_exts: set[str]
) -> set[str]:
    body = await client._request_json("GET", addresses_path(dest_domain))
    return {
        str(item.get("emergency-address-id"))
        for item in extract_list(body, "addresses")
        if item.get("emergency-address-id")
    }


async def _fetch_time_frames_present(
    client: NetSapiensClient, dest_domain: str, _user_exts: set[str], _queue_exts: set[str]
) -> set[str]:
    body = await client._request_json("GET", time_frames_path(dest_domain))
    return {
        str(item.get("timeframe-name"))
        for item in extract_list(body, "timeframes")
        if item.get("timeframe-name")
    }


async def _fetch_dial_plans_present(
    client: NetSapiensClient, dest_domain: str, _user_exts: set[str], _queue_exts: set[str]
) -> set[str]:
    # No dedicated path helper — the in-domain dial plan is keyed by
    # name and lives at /domains/{d}/dialplans.
    body = await client._request_json("GET", f"{NS_API_BASE}/domains/{dest_domain}/dialplans")
    return {
        str(item.get("dialplan"))
        for item in extract_list(body, "dialplans")
        if item.get("dialplan")
    }


async def _fetch_phone_numbers_present(
    client: NetSapiensClient, dest_domain: str, _user_exts: set[str], _queue_exts: set[str]
) -> set[str]:
    body = await client._request_json("GET", phone_numbers_path(dest_domain))
    return {
        str(item.get("phonenumber"))
        for item in extract_list(body, "phonenumbers")
        if item.get("phonenumber")
    }


async def _fetch_call_queues_present(
    client: NetSapiensClient, dest_domain: str, _user_exts: set[str], _queue_exts: set[str]
) -> set[str]:
    body = await client._request_json("GET", call_queues_path(dest_domain))
    return {
        str(item.get("callqueue"))
        for item in extract_list(body, "callqueues")
        if item.get("callqueue")
    }


async def _fetch_auto_attendants_present(
    client: NetSapiensClient, dest_domain: str, _user_exts: set[str], _queue_exts: set[str]
) -> set[str]:
    body = await client._request_json("GET", auto_attendants_path(dest_domain))
    # AA list items key the AA ext as "user" (the AA is a user-shaped row).
    return {
        str(item.get("user")) for item in extract_list(body, "autoattendants") if item.get("user")
    }


async def _fetch_dial_rules_present(
    client: NetSapiensClient, dest_domain: str, _user_exts: set[str], _queue_exts: set[str]
) -> set[str]:
    body = await client._request_json("GET", dial_rules_path(dest_domain))
    # dial_rule writer records dest_id as the translated to-uri.
    return {
        str(item.get("dial-rule-matching-to-uri"))
        for item in extract_list(body, "dialrules")
        if item.get("dial-rule-matching-to-uri")
    }


async def _fetch_devices_present(
    client: NetSapiensClient, dest_domain: str, user_exts: set[str], _queue_exts: set[str]
) -> set[str]:
    """Per-user fetch — devices are keyed under /users/{ext}/devices.

    The domain-wide /domains/{d}/phones endpoint returns user-shaped
    rows with embedded per-line URIs, not a flat device list — its
    dest-id-equivalent is the SIP URI, not the device name we record.
    Per-user is the correct shape.
    """
    present: set[str] = set()
    for ext in user_exts:
        try:
            body = await client._request_json("GET", user_devices_path(dest_domain, ext))
        except Exception as exc:
            log.warning("validate: /users/%s/devices fetch failed: %s", ext, exc)
            continue
        for item in extract_list(body, "devices"):
            name = item.get("device")
            if name:
                present.add(str(name))
    return present


async def _fetch_answer_rules_present(
    client: NetSapiensClient, dest_domain: str, user_exts: set[str], _queue_exts: set[str]
) -> set[str]:
    """Per-user fetch — answer rules are keyed under /users/{ext}/answerrules.

    Validator records dest_id as the time-frame name. To match against
    a per-user listing we synthesize "{ext}:{time-frame}" as the
    present-set key, mirroring the source_id convention from
    answer_rule.py (source_id = "{ext}:{ordinal}") only on the user
    side. Comparison happens by reconstructing the same key from the
    mapping row's (source_id user_ext + destination_entity_id).
    """
    present: set[str] = set()
    for ext in user_exts:
        try:
            body = await client._request_json("GET", user_answer_rules_path(dest_domain, ext))
        except Exception as exc:
            log.warning("validate: /users/%s/answerrules fetch failed: %s", ext, exc)
            continue
        for item in extract_list(body, "answerrules"):
            tf = item.get("time-frame")
            if tf:
                present.add(f"{ext}:{tf}")
    return present


async def _fetch_queue_agents_present(
    client: NetSapiensClient, dest_domain: str, _user_exts: set[str], _queue_exts: set[str]
) -> set[str]:
    """Domain-wide /agents endpoint — one GET per domain.

    queue_agent writer records source_id = "{queue_ext}:{user_ext}" and
    destination_entity_id = "{user_ext}@{dest_domain}". For the
    presence check we reconstruct "{queue_ext}:{user_ext}" from each
    agent row (callqueue + login-username's user part), matching the
    source_id format — simpler than reconciling against the dest id.
    """
    body = await client._request_json("GET", agents_path(dest_domain))
    present: set[str] = set()
    for item in extract_list(body, "agents"):
        queue = item.get("callqueue")
        login = item.get("login-username") or ""
        user_ext = str(login).split("@", 1)[0]
        if queue and user_ext:
            present.add(f"{queue}:{user_ext}")
    return present


# Entry-point dispatcher: entity_type -> (fetcher, key_extractor)
#
# fetcher(client, dest_domain, user_exts, queue_exts) -> set[str] of present ids
# key_extractor(mapping_row) -> str — derives the same shape of id the
#   fetcher returns for that mapping row, so set membership = present.
#
# Most entity types map identity 1:1 to destination_entity_id; the
# per-user/per-queue join cases override key_extractor to reconstruct
# the synthesized "{parent}:{child}" form their fetcher uses.

_KeyExtractor = Callable[[MigrationIdMapping], str]
_Fetcher = Callable[[NetSapiensClient, str, set[str], set[str]], Awaitable[set[str]]]


def _dest_id(m: MigrationIdMapping) -> str:
    return m.destination_entity_id


def _answer_rule_key(m: MigrationIdMapping) -> str:
    # source_entity_id is "{ext}:{ordinal}"; dest is the time-frame name.
    ext = m.source_entity_id.split(":", 1)[0]
    return f"{ext}:{m.destination_entity_id}"


def _queue_agent_key(m: MigrationIdMapping) -> str:
    # source_entity_id IS already "{queue_ext}:{user_ext}" — exactly the
    # shape our /agents fetcher returns.
    return m.source_entity_id


VALIDATORS: dict[str, tuple[_Fetcher, _KeyExtractor]] = {
    "domain": (_fetch_domain_present, _dest_id),
    "user": (_fetch_users_present, _dest_id),
    "address": (_fetch_addresses_present, _dest_id),
    "time_frame": (_fetch_time_frames_present, _dest_id),
    "dial_plan": (_fetch_dial_plans_present, _dest_id),
    "phone_number": (_fetch_phone_numbers_present, _dest_id),
    "call_queue": (_fetch_call_queues_present, _dest_id),
    "auto_attendant": (_fetch_auto_attendants_present, _dest_id),
    "dial_rule": (_fetch_dial_rules_present, _dest_id),
    "device": (_fetch_devices_present, _dest_id),
    "answer_rule": (_fetch_answer_rules_present, _answer_rule_key),
    "queue_agent": (_fetch_queue_agents_present, _queue_agent_key),
}


# ---------------------------------------------------------------------------
# Top-level runner
# ---------------------------------------------------------------------------


async def validate_run(
    session: AsyncSession,
    *,
    migration_run_id: UUID,
    dest_domain: str,
    destination_client: NetSapiensClient,
    retry_window_s: float = DEFAULT_RETRY_WINDOW_S,
) -> dict[str, Any]:
    """Validate this run's recorded writes against the destination.

    Returns the dict to store as ``migration_run.validation_report``.
    The caller commits the row.
    """
    started_at = time.monotonic()

    # Load all mapping rows for this run, group by entity_type.
    rows: list[MigrationIdMapping] = list(
        (
            await session.scalars(
                select(MigrationIdMapping).where(
                    MigrationIdMapping.migration_run_id == migration_run_id
                )
            )
        ).all()
    )

    by_type: dict[str, list[MigrationIdMapping]] = {}
    for r in rows:
        by_type.setdefault(r.source_entity_type, []).append(r)

    # Per-parent fetchers need to know which parents to query. user_exts
    # comes from the "user" mappings (devices/answer_rules are under
    # users). queue_exts isn't used by current validators but plumbed for
    # forward-compat.
    user_exts: set[str] = {
        m.destination_entity_id for m in by_type.get("user", []) if m.destination_entity_id
    }
    queue_exts: set[str] = {
        m.destination_entity_id for m in by_type.get("call_queue", []) if m.destination_entity_id
    }

    entity_reports: list[dict[str, Any]] = []

    for entity_type, mappings in sorted(by_type.items()):
        if entity_type in UNSUPPORTED_ENTITY_TYPES:
            entity_reports.append(
                {
                    "entity_type": entity_type,
                    "status": "unsupported",
                    "recorded": len(mappings),
                    "verified": 0,
                    "absent": [],
                    "note": "Validator not implemented for this entity type.",
                }
            )
            continue

        spec = VALIDATORS.get(entity_type)
        if spec is None:
            entity_reports.append(
                {
                    "entity_type": entity_type,
                    "status": "unsupported",
                    "recorded": len(mappings),
                    "verified": 0,
                    "absent": [],
                    "note": "No validator registered.",
                }
            )
            continue

        fetcher, key_extractor = spec

        try:
            present = await fetcher(destination_client, dest_domain, user_exts, queue_exts)
        except Exception as exc:
            log.exception("validate: fetcher for %s failed", entity_type)
            entity_reports.append(
                {
                    "entity_type": entity_type,
                    "status": "error",
                    "recorded": len(mappings),
                    "verified": 0,
                    "absent": [],
                    "note": f"Fetcher raised: {type(exc).__name__}: {exc}",
                }
            )
            continue

        absent: list[MigrationIdMapping] = [m for m in mappings if key_extractor(m) not in present]

        # Single retry on absent — covers Atlantech's eventual-consistency
        # lag on the bulk list endpoints. If everything was present on the
        # first try we skip the retry entirely.
        if absent:
            await asyncio.sleep(retry_window_s)
            try:
                present = await fetcher(destination_client, dest_domain, user_exts, queue_exts)
            except Exception as exc:
                log.warning("validate: retry fetcher for %s failed: %s", entity_type, exc)
            else:
                absent = [m for m in mappings if key_extractor(m) not in present]

        entity_reports.append(
            {
                "entity_type": entity_type,
                "status": "pass" if not absent else "fail",
                "recorded": len(mappings),
                "verified": len(mappings) - len(absent),
                "absent": [
                    {
                        "source_entity_id": m.source_entity_id,
                        "destination_entity_id": m.destination_entity_id,
                        "expected_match_key": key_extractor(m),
                    }
                    for m in absent
                ],
            }
        )

    duration = time.monotonic() - started_at

    has_fail = any(e["status"] == "fail" for e in entity_reports)
    has_error = any(e["status"] == "error" for e in entity_reports)
    has_unsupported = any(e["status"] == "unsupported" for e in entity_reports)
    if has_fail or has_error:
        overall = "fail"
    elif has_unsupported:
        overall = "partial"
    else:
        overall = "pass"

    return {
        "completed_at": datetime.now(UTC).isoformat(),
        "duration_seconds": round(duration, 2),
        "overall_status": overall,
        "retry_window_s": retry_window_s,
        "dest_domain": dest_domain,
        "entities": entity_reports,
    }
