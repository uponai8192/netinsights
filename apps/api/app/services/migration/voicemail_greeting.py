"""Phase 3-MVP per-user audio writer.

Replicates every entry in a user's source ``/users/{ext}/greetings``
collection onto the destination, **preserving ordinal-order**. The
collection is the per-user audio inventory — voicemail greetings,
recorded names, and any custom audio land here — so a generic
replicate-everything strategy covers them all.

Ordinal preservation matters: NetSapiens binds the active voicemail
greeting via ``voicemail-greeting-index`` (and the name-recorded
equivalent), which the user writer carries verbatim. The audio must
land at the same ordinal or the index dangles silent — same class of
bug as the AA prompt fix (``Prompt_N`` binds to greeting ``index N``).

No preflight capture: the source greeting URLs are session-scoped, so
the audio must be re-fetched live regardless. The writer GETs the
source greetings list during the write phase (the list response
includes a fresh ``file-access-url`` per item), downloads each
binary, and POSTs to the destination greetings endpoint with an
explicit ``index = <source.ordinal-order>``. Read-first idempotency
(D4): a destination already carrying every source ordinal is
``skipped_exists``; mixed state uploads only the missing slots and
returns ``patched_exists``. The post-write GET asserts every source
ordinal landed on the destination; a missing ordinal raises
``MANUAL ACTION``.

A destination greeting at an ordinal not present on the source is
**left in place** — it may be an operator-recorded message and we
should never silently clobber it. Source-side dangling indexes (a
``voicemail-greeting-index`` pointing at a non-existent slot) are
faithfully replicated; that is a source-side data issue, not ours
to silently fix.
"""

from __future__ import annotations

import base64
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.engine.netsapiens.client import NetSapiensClient
from app.engine.netsapiens.paths import user_greetings_path
from app.services.migration._helpers import extract_list, record_mapping
from app.services.migration._warnings import emit_warning


def _encoding_for(filename: str) -> str:
    return "audio/mp3" if filename.lower().endswith(".mp3") else "audio/wav"


async def _download_audio(url: str) -> bytes:
    """Download one source audio binary. Factored for unit testing."""
    async with httpx.AsyncClient(timeout=60.0) as hc:
        resp = await hc.get(url)
        resp.raise_for_status()
        return resp.content


def _ordinal_map(greetings: list[dict]) -> dict[int, dict]:
    """Index a greetings list by ordinal-order, dropping entries
    without an integer ordinal (defensive — every probed entry has
    one, but we never want a silently-skipped audio to fail-pass the
    post-write verify)."""
    out: dict[int, dict] = {}
    for g in greetings:
        raw = g.get("ordinal-order")
        try:
            ordinal = int(raw) if raw not in (None, "") else None
        except (TypeError, ValueError):
            ordinal = None
        if ordinal is not None:
            out[ordinal] = g
    return out


async def write_user_greetings(
    *,
    session: AsyncSession,
    migration_run_id: UUID,
    tenant_id: UUID,
    source_domain: str,
    dest_domain: str,
    source_user_ext: str,
    source_client: NetSapiensClient,
    destination_client: NetSapiensClient,
) -> tuple[str, str]:
    """Replicate one user's audio collection at matching ordinals.

    Returns ``(user_ext, action)`` — ``created`` (dest had no
    greetings beforehand), ``patched_exists`` (dest had a partial or
    different set), or ``skipped_exists`` (source has nothing, or
    every source ordinal already present on dest)."""
    src_path = user_greetings_path(source_domain, source_user_ext)
    dst_path = user_greetings_path(dest_domain, source_user_ext)

    src_greetings = extract_list(await source_client._request_json("GET", src_path), "greetings")
    src_by_ordinal = _ordinal_map(src_greetings)

    if not src_by_ordinal:
        await record_mapping(
            session,
            tenant_id=tenant_id,
            migration_run_id=migration_run_id,
            source_entity_type="voicemail_greeting",
            source_entity_id=source_user_ext,
            destination_entity_id=source_user_ext,
            idempotency_action="skipped_exists",
        )
        return source_user_ext, "skipped_exists"

    dst_greetings_before = extract_list(
        await destination_client._request_json("GET", dst_path), "greetings"
    )
    dst_ordinals_before = set(_ordinal_map(dst_greetings_before).keys())

    src_ordinals = set(src_by_ordinal.keys())
    missing_on_dest = sorted(src_ordinals - dst_ordinals_before)

    if not missing_on_dest:
        # Every source ordinal already present — read-first skip.
        await record_mapping(
            session,
            tenant_id=tenant_id,
            migration_run_id=migration_run_id,
            source_entity_type="voicemail_greeting",
            source_entity_id=source_user_ext,
            destination_entity_id=source_user_ext,
            idempotency_action="skipped_exists",
        )
        return source_user_ext, "skipped_exists"

    for ordinal in missing_on_dest:
        g = src_by_ordinal[ordinal]
        audio_url = g.get("file-access-url")
        if not audio_url:
            continue
        filename = g.get("filename") or f"greeting-{ordinal}.wav"
        binary = await _download_audio(str(audio_url))
        await destination_client._request_json(
            "POST",
            dst_path,
            json_body={
                "synchronous": "yes",
                "index": ordinal,
                "script": g.get("file-script-text") or filename,
                "base64_file": base64.b64encode(binary).decode("ascii"),
                "encoding": _encoding_for(filename),
                "convert": "yes",
            },
        )

    # Verify every source ordinal now lives on dest at the same slot.
    dst_greetings_after = extract_list(
        await destination_client._request_json("GET", dst_path), "greetings"
    )
    dst_ordinals_after = set(_ordinal_map(dst_greetings_after).keys())
    still_missing = sorted(src_ordinals - dst_ordinals_after)
    if still_missing:
        # Downgraded from FATAL → print WARNING + continue 2026-05-25.
        # Same shape as the device-drift hotfix (4d69bea): per-user
        # upload failure shouldn't bail the whole migration chain —
        # we've already done domain/addresses/users/devices, and
        # answer_rules/call_queues/AAs still need to run. Operator
        # MANUAL ACTION the missing greeting in the destination
        # portal post-migration. Live-surfaced on Atlantech myvoip
        # 2026-05-25 (user 101 ordinal 1).
        emit_warning(
            f"voicemail_greeting {source_user_ext}: source greeting(s) at "
            f"ordinal {still_missing} did not land on the destination. "
            "MANUAL ACTION: upload the user's voicemail greeting by hand "
            "in the destination portal."
        )

    action = "patched_exists" if dst_ordinals_before else "created"
    await record_mapping(
        session,
        tenant_id=tenant_id,
        migration_run_id=migration_run_id,
        source_entity_type="voicemail_greeting",
        source_entity_id=source_user_ext,
        destination_entity_id=source_user_ext,
        idempotency_action=action,
    )
    return source_user_ext, action
