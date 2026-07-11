"""Phase 3-MVP call-queue writer per Section 1 §1.2.10.

WRITE_ORDER position 10. Creates the domain's call queues and call
parks (one unified entity — ``callqueue-dispatch-type`` of ``"-"``
marks a park, mapped to ``"Call Park"`` on create).

Idempotency (D4): queues are addressed by extension, so read-first is
a direct ``GET /callqueues/{ext}``. NetSapiens auto-creates the
callqueue record when its backing ``system-queue`` user is created
(Step 4) — so for an already-migrated domain every queue is found by
read-first. A bare "skip" there is a **silent fidelity loss**: the
auto-created queue carries platform-default dispatch/timeout/
acceptance config, not the source's. So on an existing queue this
writer ``PUT``s the captured source config and **re-reads to confirm
persistence** — ``patched_exists``. A field that does not converge
raises (manual-action surfaced, never a hidden gap).

Agent membership is a separate sub-resource — ``write_queue_agent``
owns it; this writer only touches queue/park config.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.engine.netsapiens.client import NetSapiensClient
from app.engine.netsapiens.errors import NetSapiensNotFound
from app.engine.netsapiens.paths import call_queue_detail_path, call_queues_path
from app.models.preflight_call_queue import PreflightCallQueue
from app.services.migration._helpers import record_mapping

# Captured source attr → destination ``callqueue`` API field. These are
# the queue/park *config* fields confirmed present in the destination
# GET detail (probe). Runtime aggregates (count-agents-total,
# active-queued-calls, loggedin counts) and the null-shape
# ``callqueue-source-match`` are deliberately excluded.
_QUEUE_FIELDS: tuple[tuple[str, str], ...] = (
    ("description", "description"),
    ("callqueue_dispatch_type", "callqueue-dispatch-type"),
    ("callqueue_calculate_statistics", "callqueue-calculate-statistics"),
    ("callqueue_agent_auto_logout_after_missed", "callqueue-agent-auto-logout-after-missed"),
    ("callqueue_agent_dispatch_timeout_seconds", "callqueue-agent-dispatch-timeout-seconds"),
    ("callqueue_debug", "callqueue-debug"),
    ("callqueue_force_full_intro_playback", "callqueue-force-full-intro-playback"),
    ("callqueue_max_callback_queueing_hours", "callqueue-max-callback-queueing-hours"),
    (
        "callqueue_max_current_callers_to_accept_new_callers",
        "callqueue-max-current-callers-to-accept-new-callers",
    ),
    (
        "callqueue_max_current_wait_to_accept_new_callers_seconds",
        "callqueue-max-current-wait-to-accept-new-callers-seconds",
    ),
    ("callqueue_max_wait_timeout_minutes", "callqueue-max-wait-timeout-minutes"),
    (
        "callqueue_require_available_agents_to_accept_new_callers",
        "callqueue-require-available-agents-to-accept-new-callers",
    ),
    ("callqueue_sim_ring_1st_round", "callqueue-sim-ring-1st-round"),
    ("callqueue_sim_ring_increment", "callqueue-sim-ring-increment"),
    ("callqueue_sms_enable", "callqueue-sms-enable"),
    ("recording_configuration", "recording-configuration"),
)


def _norm(value: object) -> str:
    """Normalize a config value for comparison — numerics arrive as
    str OR int across endpoints (spec Gotcha #11)."""
    return "" if value is None else str(value).strip()


async def _patch_queue_config(
    *,
    destination_client: NetSapiensClient,
    dest_domain: str,
    ext: str,
    call_queue: PreflightCallQueue,
) -> None:
    """PUT the captured source config onto an existing destination
    queue, then re-read and confirm every sent field converged.

    Raises if any field did not persist — that is an explicit
    manual-action signal, not a silently accepted gap."""
    sent: dict[str, object] = {}
    payload: dict[str, object] = {"synchronous": "yes"}
    for attr, api_field in _QUEUE_FIELDS:
        value = getattr(call_queue, attr)
        if value is None:
            continue  # not captured — nothing to converge
        payload[api_field] = value
        sent[api_field] = value

    await destination_client._request_json(
        "PUT", call_queue_detail_path(dest_domain, ext), json_body=payload
    )

    # Verify (the user contract): a 2xx is not proof — re-read.
    after = await destination_client._request_json("GET", call_queue_detail_path(dest_domain, ext))
    drift = [
        f"{api_field} (sent={value!r}, got={after.get(api_field)!r})"
        for api_field, value in sent.items()
        if _norm(value) != _norm(after.get(api_field))
    ]
    if drift:
        raise RuntimeError(
            f"call_queue {ext}: source config did not persist via PUT — "
            f"{'; '.join(drift)}. MANUAL ACTION: set these fields by hand in the "
            f"destination portal's queue config."
        )


async def write_call_queue(
    *,
    session: AsyncSession,
    migration_run_id: UUID,
    tenant_id: UUID,
    dest_domain: str,
    call_queue: PreflightCallQueue,
    destination_client: NetSapiensClient,
) -> tuple[str, str]:
    """Create — or config-patch an existing — call queue.

    Returns ``(ext, action)``. ``action`` is ``created`` for a fresh
    POST, or ``patched_exists`` when the queue already existed and its
    source config was PUT + verified."""
    ext = call_queue.source_callqueue_ext

    try:
        await destination_client._request_json("GET", call_queue_detail_path(dest_domain, ext))
        exists = True
    except NetSapiensNotFound:
        exists = False

    if exists:
        # The queue already exists (typically auto-created with its
        # system-queue user) — apply + verify the source config.
        await _patch_queue_config(
            destination_client=destination_client,
            dest_domain=dest_domain,
            ext=ext,
            call_queue=call_queue,
        )
        action = "patched_exists"
    else:
        payload: dict[str, object] = {"synchronous": "yes", "callqueue": ext}
        dispatch = call_queue.callqueue_dispatch_type
        if dispatch:
            # "-" is the source park marker; the create enum spells it "Call Park".
            payload["callqueue-dispatch-type"] = "Call Park" if dispatch == "-" else dispatch
        for attr, api_field in _QUEUE_FIELDS:
            if api_field == "callqueue-dispatch-type":
                continue  # handled above with the park-marker mapping
            value = getattr(call_queue, attr)
            if value is not None:
                payload[api_field] = value
        await destination_client._request_json(
            "POST", call_queues_path(dest_domain), json_body=payload
        )
        action = "created"

    await record_mapping(
        session,
        tenant_id=tenant_id,
        migration_run_id=migration_run_id,
        source_entity_type="call_queue",
        source_entity_id=ext,
        destination_entity_id=ext,
        idempotency_action=action,
    )
    return ext, action
