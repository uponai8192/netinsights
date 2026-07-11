"""Phase 3-MVP queue-agent writer per Section 1 §1.2.11.

WRITE_ORDER position 11. Adds users to a call queue as agents — the
queue↔user membership join.

The source captures agents at device granularity (abc: 6 rows for
queue 2001 across 3 users — one per device-suffix variant). The
orchestrator collapses these to one membership per (queue, user);
this writer uses the ``user@domain`` ``callqueue-agent-id`` form.

Idempotency (D4): read-first list-and-match on the queue's agent
collection; a 409 on the POST is the backstop skip signal.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.engine.netsapiens.client import NetSapiensClient
from app.engine.netsapiens.errors import NetSapiensError
from app.engine.netsapiens.paths import call_queue_agents_path
from app.models.preflight_call_queue_agent import PreflightCallQueueAgent
from app.services.migration._helpers import extract_list, record_mapping
from app.services.migration._warnings import emit_warning


def _agent_user_ext(item: dict) -> str:
    """Extract the agent's user extension from a list-endpoint item."""
    raw = item.get("callqueue-agent-id") or item.get("login-username") or item.get("user") or ""
    return str(raw).removeprefix("sip:").split("@", 1)[0]


async def write_queue_agent(
    *,
    session: AsyncSession,
    migration_run_id: UUID,
    tenant_id: UUID,
    dest_domain: str,
    queue_agent: PreflightCallQueueAgent,
    destination_client: NetSapiensClient,
    queue_ext: str | None = None,
) -> tuple[str, str]:
    """Add (or skip) one queue↔user membership. Returns ``(id, action)``.

    The recorded source id is ``{queue_ext}:{user_ext}``.

    ``queue_ext`` overrides the row's ``source_callqueue_ext``. The
    orchestrator passes it explicitly when fanning a multi-queue agent
    (``queue_list="1000,1001"``) into one write per queue — the source
    /agents endpoint files such an agent under only the primary queue.
    Live-surfaced 2026-06-25 on 308_Brass_Rail.50t queue 1001.
    """
    queue_ext = queue_ext or queue_agent.source_callqueue_ext
    # Offnet queue entries (external phone numbers in the queue's
    # call list, not SIP users) have login_username=NULL per
    # migration 022. They aren't agents in the destination-user
    # sense — they're queue dial-list entries (different concept
    # on the destination platform). Skip with a MANUAL ACTION
    # warning. Live-surfaced on Atlantech myvoip 2026-05-25.
    if queue_agent.login_username is None:
        emit_warning(
            f"queue_agent {queue_ext}/{queue_agent.callqueue_agent_id}: "
            "offnet entry has no login-username (external phone number in the "
            "queue's call list). NOT migrated as a SIP-user agent. "
            "MANUAL ACTION: configure as a queue dial-list entry by hand in "
            "the destination portal."
        )
        return queue_agent.callqueue_agent_id, "skipped_offnet"
    user_ext = queue_agent.login_username.split("@", 1)[0]
    agent_id = f"{user_ext}@{dest_domain}"
    source_id = f"{queue_ext}:{user_ext}"
    path = call_queue_agents_path(dest_domain, queue_ext)

    body = await destination_client._request_json("GET", path)
    for item in extract_list(body, "agents"):
        if _agent_user_ext(item) == user_ext:
            await record_mapping(
                session,
                tenant_id=tenant_id,
                migration_run_id=migration_run_id,
                source_entity_type="queue_agent",
                source_entity_id=source_id,
                destination_entity_id=agent_id,
                idempotency_action="skipped_exists",
            )
            return source_id, "skipped_exists"

    payload: dict[str, object] = {"synchronous": "yes", "callqueue-agent-id": agent_id}
    _optional = {
        "callqueue-agent-availability-type": queue_agent.callqueue_agent_availability_type,
        "callqueue-agent-wrap-up-allowance-seconds": (
            queue_agent.callqueue_agent_wrap_up_allowance_seconds
        ),
        "callqueue-agent-dispatch-queue-priority-ordinal": (
            queue_agent.callqueue_agent_dispatch_queue_priority_ordinal
        ),
        "auto-answer-enabled": queue_agent.auto_ans,
    }
    for key, val in _optional.items():
        if val:
            payload[key] = val

    try:
        await destination_client._request_json("POST", path, json_body=payload)
        action = "created"
    except NetSapiensError as exc:
        # 409 → the user is already an agent of this queue.
        if exc.status_code != 409:
            raise
        action = "skipped_exists"

    await record_mapping(
        session,
        tenant_id=tenant_id,
        migration_run_id=migration_run_id,
        source_entity_type="queue_agent",
        source_entity_id=source_id,
        destination_entity_id=agent_id,
        idempotency_action=action,
    )
    return source_id, action
