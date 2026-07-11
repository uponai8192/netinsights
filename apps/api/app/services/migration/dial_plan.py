"""Phase 3-MVP dial-plan writer per Section 1 §1.2.4.

WRITE_ORDER position 4. The in-domain dial plan (named after the
domain) is auto-created with the domain — there is no standalone
dial-plan create endpoint (Step 3 finding, banked in HANDOFF.md).

This writer therefore only read-firsts the destination plan and
records the source→destination mapping so ``write_dial_rule`` and
``write_user`` can resolve dial-plan references. The destination
plan name is the destination domain name.

Read-first uses the ``/dialplans/{plan}/dialrules`` sub-endpoint:
the bare ``/dialplans`` list endpoint 404s on Atlantech, but the
dialrules collection GET succeeds whenever the plan exists.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.engine.netsapiens.client import NetSapiensClient
from app.engine.netsapiens.errors import NetSapiensNotFound
from app.engine.netsapiens.paths import dial_rules_path
from app.services.migration._helpers import record_mapping


async def write_dial_plan(
    *,
    session: AsyncSession,
    migration_run_id: UUID,
    tenant_id: UUID,
    source_domain: str,
    dest_domain: str,
    destination_client: NetSapiensClient,
) -> tuple[str, str]:
    """Confirm the destination in-domain dial plan exists and record the
    mapping. Returns ``(dest_plan_name, action)``.

    The action is effectively always ``skipped_exists`` — the plan is
    auto-created with the domain. A 404 here means the auto-create
    contract broke; fail fast (D10).
    """
    try:
        await destination_client._request_json("GET", dial_rules_path(dest_domain))
    except NetSapiensNotFound as exc:
        raise RuntimeError(
            f"Destination in-domain dial plan {dest_domain!r} not found — "
            "expected auto-creation with the domain"
        ) from exc

    await record_mapping(
        session,
        tenant_id=tenant_id,
        migration_run_id=migration_run_id,
        source_entity_type="dial_plan",
        source_entity_id=source_domain,
        destination_entity_id=dest_domain,
        idempotency_action="skipped_exists",
    )
    return dest_domain, "skipped_exists"
