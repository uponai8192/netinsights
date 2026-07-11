"""Phase 3-MVP migration orchestrator per Section 1 §1.5 Step 2.

Public surface:
    run_migration(session, redis, tenant_id, preflight_run_id,
                  dry_run=False) -> MigrationRun

Loads the captured ``PreflightRunCapture`` from the supplied
``preflight_run_id`` (per D12 LOCKED — the writer reads ALL source
entity data from the captured preflight_* tables), then iterates the
D5 topological write order, producing a populated ``MigrationRun``
row.

Writer status: domain + WRITE_ORDER positions 2-7 (address,
time_frame, dial_plan, dial_rule, user, phone_number) are
implemented (Steps 3-4). Remaining entities still raise
``NotImplementedError`` naming the step where their writer arrives.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import redis.asyncio as redis_async
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings as app_settings
from app.db.tenant_context import current_tenant_id_var
from app.engine.netsapiens.client import NetSapiensClient
from app.models.domain_mapping import DomainMapping
from app.models.migration_run import MigrationRun
from app.models.platform_credential import PlatformCredential
from app.models.preflight_call_queue_agent import PreflightCallQueueAgent
from app.models.preflight_run import PreflightRun
from app.models.preflight_user_device import PreflightUserDevice
from app.services.migration._order import WRITE_ORDER
from app.services.migration._warnings import emit_warning, install_warning_collector
from app.services.migration.aa_portal_writer import (
    PORTAL_UNCONFIGURED_WARNING,
    AtlantechPortalAAWriter,
)
from app.services.migration.address import (
    filter_duplicate_addresses,
    filter_orphan_addresses,
    write_address,
)
from app.services.migration.answer_rule import write_answer_rule
from app.services.migration.auto_attendant import write_auto_attendant
from app.services.migration.call_queue import write_call_queue
from app.services.migration.device import (
    device_skip_warning,
    is_user_mode_device,
    write_device,
    write_user_mode_device,
)
from app.services.migration.dial_plan import write_dial_plan
from app.services.migration.dial_rule import write_dial_rule
from app.services.migration.domain import domain_manual_action_warning, write_domain
from app.services.migration.domain_portal_writer import AtlantechPortalDomainWriter
from app.services.migration.phone_number import write_phone_number
from app.services.migration.queue_agent import write_queue_agent
from app.services.migration.time_frame import write_time_frame
from app.services.migration.user import write_user
from app.services.migration.validate import validate_run
from app.services.migration.voicemail_greeting import write_user_greetings
from app.services.preflight import get_run_with_details

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Pre-create / validate helpers — mirror the preflight service surface so the
# router can create a pending row before enqueueing the Celery task. See
# app.services.preflight.create_pending_run for the established pattern.
# ---------------------------------------------------------------------------


class MigrationPreflightNotFound(Exception):
    """The supplied ``preflight_run_id`` does not exist (or is not visible
    in the active tenant context)."""


class MigrationPreflightNotComplete(Exception):
    """The supplied preflight_run exists but its ``status`` is not
    ``"completed"`` — the orchestrator refuses to migrate from a
    pending / running / failed capture."""


class MigrationMappingMisconfigured(Exception):
    """The preflight_run's mapping has no destination credential set —
    the writer chain has no destination to talk to."""


class MigrationAlreadyInProgress(Exception):
    """Another MigrationRun for the same mapping is already
    ``pending`` or ``running``. Concurrent migrations on the same
    destination domain are blocked (they would race on shared
    destination state)."""


async def create_pending_migration_run(
    session: AsyncSession,
    *,
    preflight_run_id: UUID,
    dry_run: bool = False,
) -> MigrationRun:
    """Validate preflight + mapping and create a pending MigrationRun row.

    Used by the POST endpoint (Phase 4 portal Phase 1) to create the row
    before enqueueing ``start_migration_task``. The caller is responsible
    for committing and then enqueueing the task.

    The row is created with ``status="pending"`` and ``started_at=None``;
    the Celery task transitions it to ``"running"`` and sets
    ``started_at`` when it picks up the work.

    Raises:
        MigrationPreflightNotFound: preflight_run row absent.
        MigrationPreflightNotComplete: preflight_run.status != "completed".
        MigrationMappingMisconfigured: mapping has no
            destination_credential_id.
        MigrationAlreadyInProgress: another MigrationRun for the same
            mapping is in pending / running state.
    """
    tenant_id = current_tenant_id_var.get()
    if tenant_id is None:
        raise RuntimeError("create_pending_migration_run called without tenant context")

    pf_run = await session.scalar(select(PreflightRun).where(PreflightRun.id == preflight_run_id))
    if pf_run is None:
        raise MigrationPreflightNotFound(f"preflight_run {preflight_run_id} not found")
    if pf_run.status != "completed":
        raise MigrationPreflightNotComplete(
            f"preflight_run {preflight_run_id} status is {pf_run.status!r}, "
            "must be 'completed' before migration"
        )

    mapping = await session.scalar(
        select(DomainMapping).where(DomainMapping.id == pf_run.mapping_id)
    )
    if mapping is None or mapping.destination_credential_id is None:
        raise MigrationMappingMisconfigured(
            f"mapping {pf_run.mapping_id} has no destination credential set — "
            "configure one on the mapping before migrating"
        )

    in_flight = await session.scalar(
        select(MigrationRun)
        .where(
            MigrationRun.mapping_id == pf_run.mapping_id,
            MigrationRun.status.in_(("pending", "running")),
        )
        .limit(1)
    )
    if in_flight is not None:
        raise MigrationAlreadyInProgress(
            f"migration_run {in_flight.id} for mapping {pf_run.mapping_id} is "
            f"already {in_flight.status!r} — wait for it to complete or fail"
        )

    run = MigrationRun(
        tenant_id=tenant_id,
        mapping_id=pf_run.mapping_id,
        preflight_run_id=preflight_run_id,
        status="pending",
    )
    session.add(run)
    await session.flush()
    return run


# Maps each entity type to the Phase 3-MVP step where its writer
# lands — surfaced in the skeleton's NotImplementedError message.
_STEP_FOR_ENTITY: dict[str, str] = {
    "domain": "3",
    "user": "3",
    "address": "4",
    "time_frame": "4",
    "dial_plan": "4",
    "dial_rule": "4",
    "phone_number": "4",
    "device": "5",
    "voicemail_greeting": "8",
    "answer_rule": "5",
    "call_queue": "6",
    "queue_agent": "6",
    "auto_attendant": "7",
    "aa_menu_node": "7",
    "audio_prompt": "7",
}


def _propagate_preflight_manual_actions(preflight_warnings: list[dict] | None) -> list[str]:
    """Convert the preflight run's ``manual_action`` warnings into the
    migration report's flat-string format.

    The preflight stores warnings as structured dicts
    (warning_code, severity, entity_type, entity_id, message,
    raw_response); the migration report stores them as flat strings.
    Only ``severity='manual_action'`` rows propagate — info /
    warning severity entries are noisy for the operator-handoff
    view and are still visible on the preflight detail page.

    Live-surfaced on fontainmechanical.com.mv 2026-05-26: the 3
    specific-dates timeframe warnings (TIMEFRAME_SPECIFIC_DATES_
    NOT_FULLY_MIGRATED) were captured into the preflight report
    but never made it into the migration report, so an operator
    looking only at the post-migration handoff could miss the
    timeframe-config follow-up. This helper closes that gap.
    """
    propagated: list[str] = []
    for w in preflight_warnings or []:
        if (w.get("severity") or "").lower() != "manual_action":
            continue
        code = w.get("warning_code", "?")
        entity_type = w.get("entity_type", "?")
        entity_id = w.get("entity_id", "?")
        message = w.get("message", "")
        propagated.append(f"[from preflight] {code} ({entity_type} {entity_id}): {message}")
    return propagated


def _single_count(action: str) -> dict[str, int]:
    """D8 count block for a single-entity writer (domain, dial_plan)."""
    return {
        "source": 1,
        "created": 1 if action == "created" else 0,
        "skipped": 1 if action == "skipped_exists" else 0,
        "patched": 1 if action == "patched_exists" else 0,
        "failed": 0,
    }


async def _resolve_smtp_fields(session: AsyncSession) -> dict[str, str] | None:
    """Resolve effective SMTP fields for this migration run.

    Precedence (Phase 4-MVP 2026-05-29):
      1. Per-tenant settings — when all 5 (smtp_from_address, hostname,
         port, username, password) are set on the current tenant, use
         those.
      2. Operator env vars — when all 5 ``settings.smtp_*`` are set,
         use those.
      3. None — no SMTP configured anywhere; the domain writer no-ops.

    Returns a dict keyed by the NetSapiens API field names
    (``email-send-*``) ready to be merged into the PUT body, or None.
    """
    # tenant context is already set by the calling task; the service
    # reads it implicitly.
    from app.services.tenant_settings import (
        get_tenant_settings,
        get_tenant_smtp_password,
    )

    snap = await get_tenant_settings(session)
    tenant_pw = await get_tenant_smtp_password(session) if snap.smtp_password_set else None
    tenant_all_set = all(
        v is not None and v != ""
        for v in (
            snap.smtp_from_address,
            snap.smtp_hostname,
            snap.smtp_port,
            snap.smtp_username,
            tenant_pw,
        )
    )
    if tenant_all_set:
        return {
            "email-send-from-address": snap.smtp_from_address or "",
            "email-send-smtp-hostname": snap.smtp_hostname or "",
            "email-send-smtp-port": snap.smtp_port or "",
            "email-send-smtp-username": snap.smtp_username or "",
            "email-send-smtp-password": tenant_pw or "",
        }

    env_all_set = all(
        v is not None and v != ""
        for v in (
            app_settings.smtp_from_address,
            app_settings.smtp_hostname,
            app_settings.smtp_port,
            app_settings.smtp_username,
            app_settings.smtp_password,
        )
    )
    if env_all_set:
        return {
            "email-send-from-address": app_settings.smtp_from_address or "",
            "email-send-smtp-hostname": app_settings.smtp_hostname or "",
            "email-send-smtp-port": app_settings.smtp_port or "",
            "email-send-smtp-username": app_settings.smtp_username or "",
            "email-send-smtp-password": app_settings.smtp_password or "",
        }

    return None


async def _tally(
    rows: list,
    writer: Callable[[object], Awaitable[tuple[str, str]]],
) -> dict[str, int]:
    """Run ``writer`` over each row, tallying created/skipped (D8).

    A writer exception propagates — the orchestrator's fail-fast
    handler (D10) marks the run failed.
    """
    counts = {"source": len(rows), "created": 0, "skipped": 0, "patched": 0, "failed": 0}
    for row in rows:
        _dest_id, action = await writer(row)
        if action == "created":
            counts["created"] += 1
        elif action == "patched_exists":
            counts["patched"] += 1
        else:
            counts["skipped"] += 1
    return counts


def _build_report(
    *,
    source_domain: str | None,
    dest_domain: str | None,
    started_at: datetime | None,
    completed_at: datetime | None,
    counts: dict[str, dict[str, int]],
    errors: list[str],
    extra_warnings: list[str] | None = None,
) -> dict[str, Any]:
    """Assemble the D8 validation report written to migration_run.report.

    Non-fatal fidelity notices are collected as ``extra_warnings``
    during the run (portal unconfigured, domain caller-ID inherit-only,
    devices not migrated)."""
    duration = None
    if started_at is not None and completed_at is not None:
        duration = (completed_at - started_at).total_seconds()
    return {
        "source_domain": source_domain,
        "destination_domain": dest_domain,
        "started_at": started_at.isoformat() if started_at else None,
        "completed_at": completed_at.isoformat() if completed_at else None,
        "duration_seconds": duration,
        "entity_counts": counts,
        "warnings": list(extra_warnings or []),
        "errors": errors,
    }


async def run_migration(
    session: AsyncSession,
    redis: redis_async.Redis,
    tenant_id: UUID,
    preflight_run_id: UUID,
    dry_run: bool = False,
    migration_run: MigrationRun | None = None,
) -> MigrationRun:
    """Orchestrate an end-to-end source→destination migration write.

    Loads the capture, transitions the ``MigrationRun`` row's status,
    and iterates ``WRITE_ORDER`` calling each entity's writer. Entities
    without a writer yet raise ``NotImplementedError``. ``dry_run``
    skips every destination write.

    Two entry shapes:
      - **CLI path** (``migration_run=None``): create the row here.
        Used by ``scripts/migrate_domain.py``.
      - **API path** (``migration_run=<pending row>``): API router
        pre-created the row + committed before enqueueing the Celery
        task; the task re-loads it and passes it in. This mirrors the
        preflight pattern — a pending row is visible to the operator's
        GET poll loop the instant the POST returns 202.

    The caller MUST set ``current_tenant_id_var`` to ``tenant_id``
    before invoking — the CLI does this at script start (D11); the
    task does it in its sync wrapper; tests set it via fixture.
    """
    if current_tenant_id_var.get() != tenant_id:
        raise RuntimeError(
            f"Tenant context mismatch: contextvar={current_tenant_id_var.get()} arg={tenant_id}"
        )

    # Load captured preflight data (D12). get_run_with_details never
    # returns None — it returns PreflightRunCapture(run=None, ...)
    # when the run id is absent. Check capture.run.
    capture = await get_run_with_details(session, preflight_run_id)
    if capture.run is None:
        raise ValueError(f"preflight_run_id {preflight_run_id} not found")

    if migration_run is None:
        migration_run = MigrationRun(
            tenant_id=tenant_id,
            mapping_id=capture.run.mapping_id,
            preflight_run_id=preflight_run_id,
            status="pending",
            started_at=datetime.now(UTC),
        )
        session.add(migration_run)
        await session.flush()
    elif migration_run.preflight_run_id != preflight_run_id:
        raise ValueError(
            f"migration_run.preflight_run_id ({migration_run.preflight_run_id}) "
            f"does not match preflight_run_id arg ({preflight_run_id})"
        )
    elif migration_run.started_at is None:
        migration_run.started_at = datetime.now(UTC)

    migration_run.status = "running"
    await session.flush()

    # D8 per-entity tallies, written to migration_run.report at run end
    # (success or failure). Steps 4-7 add a key per entity type.
    counts: dict[str, dict[str, int]] = {}
    # Set from mapping.destination_domain once the mapping loads;
    # stays None if the run fails before that (used in the report).
    dest_domain: str | None = None
    # Non-count warnings appended to the report (e.g. portal writer
    # unconfigured) — collected during the run, merged in _build_report.
    # Bound as the active collector via ContextVar so writers running
    # downstream in this task's chain (which depend on per-entity
    # state) can append MANUAL ACTION warnings without signature
    # changes. See _warnings.py.
    extra_warnings: list[str] = []
    install_warning_collector(extra_warnings)
    try:
        mapping = await session.scalar(
            select(DomainMapping).where(
                DomainMapping.id == capture.run.mapping_id,
                DomainMapping.deleted_at.is_(None),
            )
        )
        if mapping is None:
            raise ValueError(f"DomainMapping {capture.run.mapping_id} not found")
        if mapping.destination_credential_id is None:
            raise ValueError(f"DomainMapping {mapping.id} has no destination credential")
        if mapping.source_credential_id is None:
            raise ValueError(f"DomainMapping {mapping.id} has no source credential")
        destination_client = await NetSapiensClient.from_credential(
            mapping.destination_credential_id, session, redis
        )
        # Per-credential outbound proxy applied to migrated devices via
        # the platform /phones/{MAC} endpoint (see device.py).
        dest_credential = await session.scalar(
            select(PlatformCredential).where(
                PlatformCredential.id == mapping.destination_credential_id,
                PlatformCredential.deleted_at.is_(None),
            )
        )
        # Per-tenant outbound proxy override > per-credential default.
        # Live-surfaced 2026-05-29: operator switched from Atlantech's
        # core1-rkv to a self-hosted MyVoip-1 and wanted a settings-
        # page field rather than going through a developer to update
        # credential rows. Tenant setting (when non-empty) overrides.
        # Both unset -> None -> device writer skips the core-server
        # patch (no MANUAL ACTION warning fired either).
        from app.services.tenant_settings import get_tenant_settings as _gts

        tenant_snap = await _gts(session)
        provisioning_core_server = tenant_snap.outbound_proxy_server or (
            dest_credential.provisioning_core_server if dest_credential else None
        )

        # Resolve effective SMTP config for this run (Phase 4-MVP).
        # Precedence: tenant_settings (when all 5 are set) > operator
        # settings.smtp_* env vars (when all 5 are set) > None.
        # The domain writer no-ops on None.
        smtp_fields_for_run = await _resolve_smtp_fields(session)

        # Source client — needed by write_auto_attendant for the D6
        # live audio re-fetch.
        source_client = await NetSapiensClient.from_credential(
            mapping.source_credential_id, session, redis
        )
        # Portal writer for AA menu tiers — the NetSapiens v2 API drops
        # them, so write_auto_attendant replays the portal form. None
        # when ATLANTECH_PORTAL_PASSWORD is unset (menu write skipped).
        # Phase 4-MVP 2026-06-01: AA portal writer is gated entirely
        # on the destination credential's portal_username + portal_
        # password fields. No env-var fallback — that was making the
        # writer fire on ANY tenant whose destination credential
        # lacked portal fields, which meant 50Tel's runs got logged
        # into the operator's MyVoip portal with the operator's creds
        # and bounced with "expired" errors. Operators configure their
        # own destination credential's portal fields via the Edit page
        # (/credentials/{id}/portal-auth); tenants that don't need the
        # portal scraper just leave them blank and the writer is
        # skipped cleanly.
        # 2026-06-02: AA portal scraper disabled. The portal's session-
        # scope mechanism for /portal/attendants/add bounces our POSTs
        # AA portal scraper. Originally disabled 8288211 because POSTs
        # were bouncing to /portal/home — the scope endpoint
        # /portal/domains/edit/{D} doesn't actually establish session
        # scope on Atlantech, despite the GET succeeding. Re-enabled
        # 2026-06-20 after a DevTools capture of the working flow
        # revealed the correct scope endpoint:
        # /portal/domains/manage/{D}/{URL_ENCODED_DESCRIPTION}. The
        # writer scrapes /portal/domains for the description.
        #
        # Safety net in auto_attendant.py: if create_aa_shell raises
        # (session expired, /portal/home bounce on a new failure
        # mode, network error), the writer falls back to the v2-API
        # path with a WARNING — so the worst case is the prior
        # behavior (unrenderable shell, manual portal recreate),
        # never a crashed migration.
        portal_writer = (
            AtlantechPortalAAWriter.from_credential(dest_credential)
            if dest_credential is not None
            else None
        )
        if portal_writer is None and capture.auto_attendant_menu_nodes:
            extra_warnings.append(PORTAL_UNCONFIGURED_WARNING)

        # 2026-06-02: Domain portal scraper for reseller-locked fields
        # (caller-id-*, area-code, emergency-address-id, voicemail-
        # transcription, core-server). Same per-credential portal auth
        # as the AA writer. write_domain uses it as a fallback after
        # the v2-API PUT drift is detected — only fields STILL drifting
        # after the portal write surface in the MANUAL ACTION warning.
        #
        # Note: previously tried sharing the AA writer's session here
        # (5c2af79) to enforce one login per migration. That regressed
        # the AA write flow — domain writer runs first (step #1), so
        # triggering the AA writer's login that early meant the session
        # had aged when the AA writer's own step (#12+) ran, causing
        # the AA POST to bounce to /portal/home. Reverted: each portal
        # writer logs in independently when it first runs.
        domain_portal_writer = (
            AtlantechPortalDomainWriter.from_credential(dest_credential)
            if dest_credential is not None
            else None
        )

        if capture.domain is None:
            raise ValueError(f"preflight_run_id {preflight_run_id} has no captured domain")
        source_domain = capture.domain.source_domain
        # Domain-level caller-ID / area-code are inherit-only — not
        # PUT-settable; flag them as a manual follow-up in the report.
        domain_warning = domain_manual_action_warning(capture.domain)
        if domain_warning:
            extra_warnings.append(domain_warning)
        # Endpoints not migrated (mobile / softphone / ghost / unknown)
        # are filtered upstream — surface them, never a silent skip.
        skip_warning = device_skip_warning(capture.user_devices)
        if skip_warning:
            extra_warnings.append(skip_warning)
        # Propagate the preflight run's manual_action warnings into the
        # migration report (e.g., specific-dates timeframes that need
        # manual destination config). Without this, operators looking
        # only at the post-migration handoff miss capture-time follow-ups.
        for propagated in _propagate_preflight_manual_actions(capture.run.warnings):
            extra_warnings.append(propagated)
        # Destination domain name comes from the mapping — each mapping
        # carries its own naming convention (not a hardcoded postscript).
        dest_domain = mapping.destination_domain
        run_id = migration_run.id

        for entity_type in WRITE_ORDER:
            # Dry-run skips all writes; aa_menu_node + audio_prompt have
            # no separate v2 endpoint — they are absorbed into
            # write_auto_attendant.
            if dry_run or entity_type in ("aa_menu_node", "audio_prompt"):
                continue
            print(f"  Writing {entity_type}...", flush=True)
            if entity_type == "domain":
                _, action = await write_domain(
                    session=session,
                    migration_run_id=run_id,
                    tenant_id=tenant_id,
                    source_domain=capture.domain,
                    destination_domain_name=dest_domain,
                    destination_client=destination_client,
                    smtp_fields=smtp_fields_for_run,
                    preferred_server_location=provisioning_core_server,
                    domain_portal_writer=domain_portal_writer,
                    reseller=(dest_credential.reseller if dest_credential else None),
                )
                counts["domain"] = _single_count(action)
            elif entity_type == "address":
                # Two filters compose. Both keep the destination clean by
                # skipping address rows that have no migration value.
                #
                # 1. Orphans: captured on source but no entity references
                #    them. Live-surfaced 2026-05-26 (2 of 12 myvoip rows).
                # 2. Physical duplicates: multiple source rows for the
                #    same physical location (each gets its own
                #    emergency-address-id, accumulated over time as
                #    devices got re-provisioned). The destination needs
                #    ONE row per physical location — device.py does NOT
                #    write per-device emergency-address-id, so devices
                #    inherit from their user, which inherits from the
                #    surviving canonical address. Live-surfaced
                #    2026-05-26 (8 device-only rows all pointing at the
                #    same office, 5 belonging to one user).
                addresses_to_write, orphan_addresses = filter_orphan_addresses(
                    capture.addresses, capture.address_references
                )
                addresses_to_write, duplicate_addresses = filter_duplicate_addresses(
                    addresses_to_write
                )
                if orphan_addresses:
                    orphan_ids = sorted(a.source_emergency_address_id for a in orphan_addresses)
                    emit_warning(
                        f"address: skipped {len(orphan_addresses)} orphan address(es) "
                        f"({', '.join(orphan_ids)}) — captured on source but no entity "
                        "(domain / user / device / caller-id) references them. NOT migrated."
                    )
                if duplicate_addresses:
                    dup_ids = sorted(a.source_emergency_address_id for a in duplicate_addresses)
                    emit_warning(
                        f"address: skipped {len(duplicate_addresses)} duplicate address(es) "
                        f"({', '.join(dup_ids)}) — physical address (line-1 + city + state + "
                        "postal) matches an already-kept row. Destination devices inherit "
                        "their E911 address from their user; per-device duplicates have no "
                        "migration value. NOT migrated."
                    )
                counts["address"] = await _tally(
                    addresses_to_write,
                    lambda r: write_address(
                        session=session,
                        migration_run_id=run_id,
                        tenant_id=tenant_id,
                        dest_domain=dest_domain,
                        address=r,
                        destination_client=destination_client,
                    ),
                )
            elif entity_type == "time_frame":
                counts["time_frame"] = await _tally(
                    capture.time_frames,
                    lambda r: write_time_frame(
                        session=session,
                        migration_run_id=run_id,
                        tenant_id=tenant_id,
                        dest_domain=dest_domain,
                        time_frame=r,
                        dow_entries=[
                            d
                            for d in capture.days_of_week_entries
                            if d.preflight_time_frame_id == r.id
                        ],
                        destination_client=destination_client,
                    ),
                )
            elif entity_type == "dial_plan":
                _, action = await write_dial_plan(
                    session=session,
                    migration_run_id=run_id,
                    tenant_id=tenant_id,
                    source_domain=source_domain,
                    dest_domain=dest_domain,
                    destination_client=destination_client,
                )
                counts["dial_plan"] = _single_count(action)
            elif entity_type == "dial_rule":
                counts["dial_rule"] = await _tally(
                    capture.dial_rules,
                    lambda r: write_dial_rule(
                        session=session,
                        migration_run_id=run_id,
                        tenant_id=tenant_id,
                        source_domain=source_domain,
                        dest_domain=dest_domain,
                        dial_rule=r,
                        destination_client=destination_client,
                    ),
                )
            elif entity_type == "user":
                counts["user"] = await _tally(
                    [u for u in capture.users if u.is_destination_writable],
                    lambda r: write_user(
                        session=session,
                        migration_run_id=run_id,
                        tenant_id=tenant_id,
                        dest_domain=dest_domain,
                        user=r,
                        destination_client=destination_client,
                    ),
                )
            elif entity_type == "phone_number":
                counts["phone_number"] = await _tally(
                    capture.phone_numbers,
                    lambda r: write_phone_number(
                        session=session,
                        migration_run_id=run_id,
                        tenant_id=tenant_id,
                        dest_domain=dest_domain,
                        phone_number=r,
                        destination_client=destination_client,
                    ),
                )
            elif entity_type == "device":
                # Per-device dispatch:
                #
                # - PHYSICAL devices (PHYSICAL_PHONE_ACTIVE / _INACTIVE)
                #   go through ``write_device`` with the existing
                #   per-user bare-ext rename: the first writable
                #   physical device for a user gets renamed to the bare
                #   ext (drops Viirtue's "c" ghost suffix). Subsequent
                #   physical devices for the same user keep their source
                #   name. Live-surfaced 2026-05-25 myvoip: user 202 had
                #   202d/202/202g (different MACs+models); naive rename
                #   collapsed them to a single dest "202".
                #
                # - USER-MODE devices (acrobits / netsapiens mobile /
                #   other softphones — see services.migration.device.
                #   is_user_mode_device) go through
                #   ``write_user_mode_device``. Source name preserved
                #   verbatim (e.g. 200i / 200a / 200d) because operators
                #   encode the app type in the suffix. No SIP password,
                #   no MAC, no bare-ext contention with physical phones.
                #   Live-surfaced 2026-05-28 24-7fireprotection: mobile
                #   apps "logged in" but never registered because the
                #   destination had no device record for SIP REGISTER
                #   to land on.
                writable_devices = [d for d in capture.user_devices if d.is_destination_writable]
                physical_devices = [d for d in writable_devices if not is_user_mode_device(d)]
                user_mode_devices = [d for d in writable_devices if is_user_mode_device(d)]

                seen_user_exts: set[str] = set()
                physical_targets: list[tuple[PreflightUserDevice, str]] = []
                for d in physical_devices:
                    if d.source_user_ext in seen_user_exts:
                        dest_name = d.device  # sibling physical — preserve source
                    else:
                        dest_name = d.source_user_ext  # first physical — bare-ext rename
                        seen_user_exts.add(d.source_user_ext)
                    physical_targets.append((d, dest_name))

                physical_counts = await _tally(
                    physical_targets,
                    lambda pair: write_device(
                        session=session,
                        migration_run_id=run_id,
                        tenant_id=tenant_id,
                        dest_domain=dest_domain,
                        device=pair[0],
                        destination_client=destination_client,
                        provisioning_core_server=provisioning_core_server,
                        dest_name=pair[1],
                        domain_portal_writer=domain_portal_writer,
                        reseller=(dest_credential.reseller if dest_credential else None),
                    ),
                )
                user_mode_counts = await _tally(
                    user_mode_devices,
                    lambda d: write_user_mode_device(
                        session=session,
                        migration_run_id=run_id,
                        tenant_id=tenant_id,
                        dest_domain=dest_domain,
                        device=d,
                        destination_client=destination_client,
                    ),
                )
                # Sum the per-action counts across the two writers. The
                # ``source`` field is added separately (not part of the
                # per-action sum). All other actions add cleanly.
                counts["device"] = {
                    "source": physical_counts["source"] + user_mode_counts["source"],
                    "created": physical_counts["created"] + user_mode_counts["created"],
                    "skipped": physical_counts["skipped"] + user_mode_counts["skipped"],
                    "patched": physical_counts["patched"] + user_mode_counts["patched"],
                    "failed": physical_counts["failed"] + user_mode_counts["failed"],
                }
            elif entity_type == "voicemail_greeting":
                # Per-user audio (voicemail greetings, recorded names,
                # custom). Discovered live during the write — no
                # preflight capture; the source URLs are session-scoped
                # and must be re-fetched at write time regardless.
                counts["voicemail_greeting"] = await _tally(
                    [u for u in capture.users if u.is_destination_writable],
                    lambda u: write_user_greetings(
                        session=session,
                        migration_run_id=run_id,
                        tenant_id=tenant_id,
                        source_domain=source_domain,
                        dest_domain=dest_domain,
                        source_user_ext=u.source_user_ext,
                        source_client=source_client,
                        destination_client=destination_client,
                    ),
                )
            elif entity_type == "answer_rule":
                # Only answer rules owned by a written (writable) user.
                writable_exts = {
                    u.source_user_ext for u in capture.users if u.is_destination_writable
                }
                counts["answer_rule"] = await _tally(
                    [r for r in capture.user_answer_rules if r.source_user_ext in writable_exts],
                    lambda r: write_answer_rule(
                        session=session,
                        migration_run_id=run_id,
                        tenant_id=tenant_id,
                        dest_domain=dest_domain,
                        answer_rule=r,
                        destination_client=destination_client,
                    ),
                )
            elif entity_type == "call_queue":
                counts["call_queue"] = await _tally(
                    capture.call_queues,
                    lambda r: write_call_queue(
                        session=session,
                        migration_run_id=run_id,
                        tenant_id=tenant_id,
                        dest_domain=dest_domain,
                        call_queue=r,
                        destination_client=destination_client,
                    ),
                )
            elif entity_type == "queue_agent":
                # The source captures agents at device granularity;
                # collapse to one membership per (queue, user). Offnet
                # entries (login_username=NULL per migration 022;
                # external phone numbers in the queue's call list, not
                # SIP users) are passed through unchanged — the writer
                # handles them with a MANUAL ACTION warning + skip.
                # Live-surfaced on Atlantech myvoip 2026-05-25.
                #
                # Multi-queue agents (queue_list="1000,1001") are filed
                # by the source /agents endpoint under the primary queue
                # only; fan them out to one (agent, queue) pair per
                # listed queue so the writer creates the membership on
                # every queue. Live-surfaced 2026-06-25 on
                # 308_Brass_Rail.50t queue 1001.
                seen: set[tuple[str, str]] = set()
                expanded: list[tuple[PreflightCallQueueAgent, str | None]] = []
                for a in capture.call_queue_agents:
                    if a.login_username is None:
                        expanded.append((a, None))
                        continue
                    user_ext = a.login_username.split("@", 1)[0]
                    queue_exts = [
                        q.strip() for q in (a.queue_list or "").split(",") if q.strip()
                    ] or [a.source_callqueue_ext]
                    for qx in queue_exts:
                        key = (qx, user_ext)
                        if key in seen:
                            continue
                        seen.add(key)
                        expanded.append((a, qx))
                counts["queue_agent"] = await _tally(
                    expanded,
                    lambda r: write_queue_agent(
                        session=session,
                        migration_run_id=run_id,
                        tenant_id=tenant_id,
                        dest_domain=dest_domain,
                        queue_agent=r[0],
                        queue_ext=r[1],
                        destination_client=destination_client,
                    ),
                )
            elif entity_type == "auto_attendant":
                counts["auto_attendant"] = await _tally(
                    capture.auto_attendants,
                    lambda r: write_auto_attendant(
                        session=session,
                        migration_run_id=run_id,
                        tenant_id=tenant_id,
                        source_domain=source_domain,
                        dest_domain=dest_domain,
                        auto_attendant=r,
                        menu_nodes=[
                            n
                            for n in capture.auto_attendant_menu_nodes
                            if n.preflight_auto_attendant_id == r.id
                        ],
                        source_client=source_client,
                        destination_client=destination_client,
                        portal_writer=portal_writer,
                    ),
                )
            else:
                raise NotImplementedError(
                    f"Entity writer for {entity_type!r} not yet "
                    f"implemented; lands in Phase 3-MVP Step "
                    f"{_STEP_FOR_ENTITY.get(entity_type, '?')}"
                )
            tally = counts.get(entity_type)
            if tally is not None:
                print(
                    f"  {entity_type:<20s} created={tally['created']} "
                    f"skipped={tally['skipped']} patched={tally['patched']} "
                    f"failed={tally['failed']}",
                    flush=True,
                )
            # 2026-06-25: commit after EVERY entity-type completes so a
            # late-stage crash (e.g. answer_rule POST 404'ing on a
            # missing user) doesn't roll back the migration_id_mapping
            # records we already wrote. Pre-fix: a single transaction
            # held across the whole run lost all mappings on the first
            # exception, so the operator couldn't see what had landed.
            # Now: mappings up to the last successfully-completed
            # entity-type survive; only the crashing entity-type's
            # partial work is lost. The task wrapper still marks the
            # run "failed" via a SEPARATE session on exception.
            await session.commit()

        migration_run.status = "completed"
        migration_run.completed_at = datetime.now(UTC)
        migration_run.report = _build_report(
            source_domain=source_domain,
            dest_domain=dest_domain,
            started_at=migration_run.started_at,
            completed_at=migration_run.completed_at,
            counts=counts,
            errors=[],
            extra_warnings=extra_warnings,
        )

        # Post-WRITE_ORDER existence check (services.migration.validate).
        # Answers "did what we wrote actually stick?" by diffing
        # migration_id_mapping against destination list endpoints.
        # Failure here doesn't fail the run — the writes did succeed;
        # the operator just sees absent entities in the validation card
        # and can re-validate after Atlantech's eventual consistency
        # catches up, or treat them as MANUAL ACTION items.
        try:
            migration_run.validation_report = await validate_run(
                session,
                migration_run_id=run_id,
                dest_domain=dest_domain,
                destination_client=destination_client,
            )
        except Exception as exc:
            log.exception("validate_run failed for run %s", run_id)
            migration_run.validation_report = {
                "completed_at": datetime.now(UTC).isoformat(),
                "overall_status": "error",
                "error": f"{type(exc).__name__}: {exc}",
                "entities": [],
            }

        await session.flush()
    except Exception as exc:
        migration_run.status = "failed"
        migration_run.error_message = f"{type(exc).__name__}: {exc}"
        migration_run.completed_at = datetime.now(UTC)
        migration_run.report = _build_report(
            source_domain=capture.domain.source_domain if capture.domain else None,
            dest_domain=dest_domain,
            started_at=migration_run.started_at,
            completed_at=migration_run.completed_at,
            counts=counts,
            errors=[f"{type(exc).__name__}: {exc}"],
            extra_warnings=extra_warnings,
        )
        await session.flush()
        raise

    return migration_run
