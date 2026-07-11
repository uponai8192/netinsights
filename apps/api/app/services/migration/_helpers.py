"""Phase 3-MVP migration helpers per Section 1 §1.5 Step 2.

Public surface:
  - ``get_destination_id`` — D4 read-first idempotency lookup.
  - ``record_mapping`` — D3 source→destination mapping write.
  - ``poll_until_queryable`` — D7 forced-sync poll-until-200.
  - ``translate_dial_rule_host`` — rewrite a dial-rule host/domain
    field from the source domain to the destination domain (spec
    NETSAPIENS_API_SPEC.md:1610). The dial-rule writer copies all
    captured fields verbatim; this helper is the rewrite step.
"""

from __future__ import annotations

import asyncio
import re
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.engine.netsapiens.client import NetSapiensClient
from app.engine.netsapiens.errors import NetSapiensNotFound
from app.models.migration_id_mapping import MigrationIdMapping

_VALID_ACTIONS = ("created", "skipped_exists", "patched_exists")

_BRACKET_CHARS = re.compile(r"[<\[]")


def translate_dial_rule_host(
    value: str | None,
    *,
    source_domain: str,
    dest_domain: str,
) -> tuple[str | None, str | None]:
    """Rewrite a dial-rule HOST-translation field for the destination domain.

    Returns ``(new_value, warning)``. ``warning`` is non-None when the
    value is a literal that doesn't match ``source_domain`` and was left
    unmodified — the caller should surface it via ``emit_warning``.

    Bracketed macros (``<OwnDomain>``, ``<OwnSite><OwnDomain>``) and
    wildcard patterns (``[*]``) are NetSapiens-resolved at call time and
    are returned unchanged regardless of which domain owns the rule.
    Only fields known to mean "host/domain" should be passed in here —
    never USER, NAME, or SCHEME translation fields.
    """
    if not value:
        return value, None
    if _BRACKET_CHARS.search(value):
        return value, None
    if value.lower() == source_domain.lower():
        return dest_domain, None
    if source_domain.lower() in value.lower():
        pattern = re.compile(re.escape(source_domain), re.IGNORECASE)
        return pattern.sub(dest_domain, value), None
    return value, (
        f"dial-rule host field {value!r} does not reference source domain "
        f"{source_domain!r} — left unmodified. MANUAL ACTION: confirm this "
        f"value is correct on the destination (it may reference a different "
        f"domain/account not covered by this migration)."
    )


def extract_list(body: object, key: str) -> list[dict]:
    """Normalize a NetSapiens v2 list response to a plain list.

    The v2 list endpoints return either a bare array or a
    ``{key: [...]}`` wrapper. Returns ``[]`` for any other shape.
    """
    if isinstance(body, list):
        return body
    if isinstance(body, dict):
        val = body.get(key)
        if isinstance(val, list):
            return val
        for v in body.values():
            if isinstance(v, list):
                return v
    return []


async def get_destination_id(
    session: AsyncSession,
    migration_run_id: UUID,
    source_entity_type: str,
    source_entity_id: str,
) -> str | None:
    """Look up the destination id for a previously-mapped source entity.

    Returns the ``destination_entity_id`` string if a mapping exists
    for ``(migration_run_id, source_entity_type, source_entity_id)``;
    returns None if the entity has not been written yet.

    The tenant filter is injected by the ``do_orm_execute`` event
    hook — ``current_tenant_id_var`` must be set by the caller.
    """
    return await session.scalar(
        select(MigrationIdMapping.destination_entity_id).where(
            MigrationIdMapping.migration_run_id == migration_run_id,
            MigrationIdMapping.source_entity_type == source_entity_type,
            MigrationIdMapping.source_entity_id == source_entity_id,
        )
    )


async def record_mapping(
    session: AsyncSession,
    tenant_id: UUID,
    migration_run_id: UUID,
    source_entity_type: str,
    source_entity_id: str,
    destination_entity_id: str,
    idempotency_action: str,
) -> MigrationIdMapping:
    """Record a source→destination entity-id mapping (D3).

    ``idempotency_action`` must be ``"created"``, ``"skipped_exists"``,
    or ``"patched_exists"`` (the latter: an entity that already existed
    and was updated in place with the source's field values).

    The caller must ensure no duplicate
    ``(run, type, source_id)`` tuple exists — the UNIQUE constraint
    raises ``IntegrityError`` on conflict, which is the correct
    fail-fast behavior (a duplicate would indicate a writer bug,
    not a recoverable state).
    """
    if idempotency_action not in _VALID_ACTIONS:
        raise ValueError(
            f"idempotency_action must be one of {_VALID_ACTIONS}, got {idempotency_action!r}"
        )

    mapping = MigrationIdMapping(
        tenant_id=tenant_id,
        migration_run_id=migration_run_id,
        source_entity_type=source_entity_type,
        source_entity_id=source_entity_id,
        destination_entity_id=destination_entity_id,
        idempotency_action=idempotency_action,
    )
    session.add(mapping)
    await session.flush()
    return mapping


async def poll_until_queryable(
    client: NetSapiensClient,
    path: str,
    timeout_seconds: float = 30.0,
    interval_seconds: float = 0.2,
) -> dict:
    """Poll a destination entity GET endpoint until it returns 200 (D7).

    NetSapiens v2 forced-sync gotcha (Spec §3.5): an ID-generating
    create can return 200/202 before the entity is queryable via its
    own GET endpoint. The writer calls this after such a create so
    that subsequent dependent writes against the entity succeed.

    Returns the entity body on the first 200. Raises ``TimeoutError``
    if ``timeout_seconds`` elapses with the endpoint still 404ing.

    Tightly bounded: 200ms interval, 30s default timeout → ≤150
    polls. At abc scale this resolves in 1-3 polls per entity.
    """
    loop = asyncio.get_event_loop()
    deadline = loop.time() + timeout_seconds

    while loop.time() < deadline:
        try:
            return await client._request_json("GET", path)
        except NetSapiensNotFound:
            await asyncio.sleep(interval_seconds)

    raise TimeoutError(
        f"poll_until_queryable: {path!r} did not return 200 within {timeout_seconds}s"
    )
