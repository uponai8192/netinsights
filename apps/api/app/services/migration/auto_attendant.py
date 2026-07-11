"""Phase 3-MVP auto-attendant writer per Section 1 §1.2.12-14.

WRITE_ORDER position 12 — and the only writer for the AA cluster.
NetSapiens v2 has no separate menu-node or audio-prompt create
endpoint, so positions 13-14 (aa_menu_node, audio_prompt) are
absorbed here.

``POST /domains/{d}/autoattendants`` only persists the AA *shell* —
it silently drops the nested ``auto-attendant`` menu tier on both
POST and PUT (confirmed live across three payload shapes; spec §6.11
gotcha). The menu tier (``option-N`` keypress routing) is therefore
written via the Atlantech portal's own CakePHP form endpoint — see
``aa_portal_writer.AtlantechPortalAAWriter``.

Audio (D6): NetSapiens binds AA prompt ``Prompt_N`` to the greeting
at ``index`` ``N`` (the AA detail's ``audio`` block resolves that
link), so the audio can only be uploaded once the destination has
assigned its prompt id. The writer re-fetches the source AA detail
for a fresh (session-scoped) access URL, downloads the binary, POSTs
it as a greeting at the prompt-matching ``index``, then re-reads the
AA detail to confirm ``audio`` bound. The upload runs on both the
create and patch paths — a mis-slotted greeting self-heals on re-run.

The AA's backing user (service-code ``system-aa``) is not in the
writable-user set (Step 4 skips it), so this writer creates it first.
"""

from __future__ import annotations

import base64
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.engine.netsapiens.client import NetSapiensClient
from app.engine.netsapiens.errors import NetSapiensNotFound
from app.engine.netsapiens.paths import (
    auto_attendant_detail_path,
    auto_attendants_path,
    user_detail_path,
    user_greetings_path,
    users_path,
)
from app.models.preflight_auto_attendant import PreflightAutoAttendant
from app.models.preflight_auto_attendant_menu_node import PreflightAutoAttendantMenuNode
from app.services.migration._helpers import extract_list, record_mapping
from app.services.migration._warnings import emit_warning
from app.services.migration.aa_portal_writer import AtlantechPortalAAWriter


def _has_nested_tiers(menu_nodes: list[PreflightAutoAttendantMenuNode]) -> bool:
    """True when the captured AA menu tree has sub-tiers — any node
    that hangs off a parent option (a multi-level "press 2, then
    press 1" tree).

    The capture layer fully models nested trees (the
    ``parent_auto_attendant_menu_node_id`` self-FK), but the portal
    writer only persists a single tier. A nested tree must therefore
    be flagged, never silently flattened — see write_auto_attendant."""
    return any(n.parent_auto_attendant_menu_node_id is not None for n in menu_nodes)


def _encoding_for(filename: str) -> str:
    return "audio/mp3" if filename.lower().endswith(".mp3") else "audio/wav"


async def _download_audio(url: str) -> bytes:
    """Download the source audio binary. Factored out so unit tests
    can substitute it without real network I/O."""
    async with httpx.AsyncClient(timeout=60.0) as hc:
        resp = await hc.get(url)
        resp.raise_for_status()
        return resp.content


async def _write_greeting(
    *,
    destination_client: NetSapiensClient,
    source_client: NetSapiensClient,
    source_domain: str,
    dest_domain: str,
    aa_user: str,
    source_prompt: str,
    dest_prompt: str,
    root: PreflightAutoAttendantMenuNode | None,
) -> None:
    """Upload the AA greeting at the prompt-matching ordinal.

    NetSapiens binds AA prompt ``Prompt_N`` to the greeting whose
    ``index`` equals ``N``; the greetings POST honours an explicit
    ``index`` but auto-assigns slot 1 when it is omitted — which
    leaves the AA silent whenever its prompt id is anything else.
    After the upload the AA detail is re-read to confirm the ``audio``
    block bound to the prompt.

    A no-op only when there is no captured recording. An AA may carry
    BOTH a recorded ``audio_filename`` and a TTS ``tts_voice_id`` (the
    capture grabs both); NetSapiens plays the recorded audio when
    present, so we upload it. Live-surfaced on Atlantech myvoip
    2026-05-25: pre-fix the writer short-circuited on any non-empty
    ``tts_voice_id``, silently dropping recorded greetings."""
    if root is None or not root.audio_filename:
        return
    ordinal = dest_prompt.removeprefix("Prompt_")
    if not ordinal.isdigit():
        return

    # The source access URL is session-scoped — re-fetch the source AA
    # detail live for a fresh one rather than trusting the capture.
    src_detail = await source_client._request_json(
        "GET", auto_attendant_detail_path(source_domain, aa_user, source_prompt)
    )
    audio_url = (src_detail.get("audio") or {}).get("file-access-url")
    if not audio_url:
        return
    binary = await _download_audio(str(audio_url))

    await destination_client._request_json(
        "POST",
        user_greetings_path(dest_domain, aa_user),
        json_body={
            "synchronous": "yes",
            # index = the prompt ordinal — the slot the AA prompt binds to.
            "index": int(ordinal),
            "script": root.audio_script_text or root.audio_filename or "AA greeting",
            "base64_file": base64.b64encode(binary).decode("ascii"),
            "encoding": _encoding_for(root.audio_filename or ""),
            # convert=yes lets NetSapiens transcode to its required PCM form.
            "convert": "yes",
        },
    )

    detail = await destination_client._request_json(
        "GET", auto_attendant_detail_path(dest_domain, aa_user, dest_prompt)
    )
    bound = detail.get("audio")
    if not isinstance(bound, dict) or str(bound.get("ordinal-order")) != ordinal:
        # Same downgrade pattern as _write_menu's portal-write failure
        # (7020586): a per-AA bind failure shouldn't bail the whole
        # migration. The greeting POST itself succeeded — the audio is
        # on the destination, just not linked to this AA prompt slot.
        # Live-surfaced on Atlantech myvoip 2026-05-25: NetSapiens v2
        # did not auto-bind greeting index N to AA Prompt_N as the v45
        # spec implies — empirically the binding needs a separate
        # portal action on Atlantech.
        emit_warning(
            f"auto_attendant {aa_user}: greeting POST succeeded but did not "
            f"auto-bind to {dest_prompt} (detail.audio={bound!r}). MANUAL "
            "ACTION: open the AA in the destination portal's Attendant Designer "
            "and link the uploaded greeting to the AA's starting prompt."
        )


async def _write_menu(
    *,
    portal_writer: AtlantechPortalAAWriter | None,
    dest_domain: str,
    aa_user: str,
    dest_prompt: str,
    attendant_name: str,
    root: PreflightAutoAttendantMenuNode | None,
) -> None:
    """Write the AA menu tier via the Atlantech portal form endpoint.

    The NetSapiens v2 API drops the tier on POST/PUT, so the portal
    form is the only path that persists keypress routing. A no-op
    when the portal writer is unconfigured or the AA has no options."""
    if portal_writer is None or root is None or not (root.options or {}):
        return
    ordinal = dest_prompt.removeprefix("Prompt_")
    if not ordinal.isdigit():
        return
    try:
        await portal_writer.write_aa_menu(
            destination_domain=dest_domain,
            aa_user=aa_user,
            dest_prompt_id=dest_prompt,
            prompt_ordinal=int(ordinal),
            attendant_name=attendant_name,
            options=root.options or {},
        )
    except RuntimeError as exc:
        # Same downgrade pattern as the other Phase 3-MVP hotfixes
        # (4d69bea / ec93ac3 / 9207713 / a64be1a / 6ab90fc): per-AA
        # portal-write failure shouldn't bail the whole migration.
        # The AA shell exists on the destination (v2 API created it);
        # only the menu tier (keypress routing) didn't land. Operator
        # MANUAL ACTION to configure menu in the destination portal's
        # Attendant Designer — same fallback already documented in
        # the dry-run report's ATLANTECH_PORTAL_PASSWORD-unset
        # warning. Live-surfaced on Atlantech myvoip 2026-05-25: the
        # PORTAL_BASE constant in aa_portal_writer.py is hardcoded to
        # the my-voip source portal, not Atlantech's portal — fails
        # 503 immediately for any non-my-voip destination. The
        # write_aa_menu plumbing needs a real per-destination portal
        # URL refactor before customer-facing migrations beyond
        # my-voip ← → my-voip can rely on it.
        emit_warning(
            f"auto_attendant {aa_user}/{dest_prompt}: portal menu "
            f"write failed ({exc}). MANUAL ACTION: configure the AA keypad "
            "options by hand in the destination portal's Attendant Designer."
        )


async def write_auto_attendant(
    *,
    session: AsyncSession,
    migration_run_id: UUID,
    tenant_id: UUID,
    source_domain: str,
    dest_domain: str,
    auto_attendant: PreflightAutoAttendant,
    menu_nodes: list[PreflightAutoAttendantMenuNode],
    source_client: NetSapiensClient,
    destination_client: NetSapiensClient,
    portal_writer: AtlantechPortalAAWriter | None,
) -> tuple[str, str]:
    """Create (or repair) one destination auto attendant.

    POST persists only the shell; the menu tier is written via the
    Atlantech portal form endpoint. A read-first match re-writes the
    menu to repair a stale shell (``patched_exists``). Returns
    ``({user}:{prompt}, action)``."""
    aa_user = auto_attendant.source_user_ext
    starting_prompt = auto_attendant.starting_prompt or ""
    source_id = f"{aa_user}:{starting_prompt}"
    attendant_name = auto_attendant.attendant_name or "Auto Attendant"

    # Nested sub-tiers are captured but the portal writer persists only
    # a single tier. Fail loud and early rather than silently dropping
    # the sub-menus — the operator builds the whole tree by hand.
    if _has_nested_tiers(menu_nodes):
        raise RuntimeError(
            f"auto_attendant {aa_user}: source menu has nested sub-tiers — the "
            f"portal writer supports single-tier menus only. MANUAL ACTION: build "
            f"this auto attendant's full menu tree by hand in the destination "
            f"portal's Attendant Designer (audio + tier-1 + sub-menus)."
        )

    root = next(
        (n for n in menu_nodes if n.parent_auto_attendant_menu_node_id is None),
        menu_nodes[0] if menu_nodes else None,
    )

    # Read-first (D4): the destination assigns its OWN starting-prompt
    # id on create (source "Prompt_200001" → dest "Prompt_100"), so the
    # source prompt id can't be used to address the AA. List-and-match
    # on the AA's backing user instead (one AA per system-aa user).
    # A match means the AA exists — but POST drops the menu tier, so it
    # may be a bare shell; re-write the menu to repair it (self-healing).
    existing = await destination_client._request_json("GET", auto_attendants_path(dest_domain))
    for item in extract_list(existing, "autoattendants"):
        if item.get("user") == aa_user:
            dest_prompt = item.get("starting-prompt")
            if dest_prompt:
                await _write_menu(
                    portal_writer=portal_writer,
                    dest_domain=dest_domain,
                    aa_user=aa_user,
                    dest_prompt=str(dest_prompt),
                    attendant_name=attendant_name,
                    root=root,
                )
                await _write_greeting(
                    destination_client=destination_client,
                    source_client=source_client,
                    source_domain=source_domain,
                    dest_domain=dest_domain,
                    aa_user=aa_user,
                    source_prompt=starting_prompt,
                    dest_prompt=str(dest_prompt),
                    root=root,
                )
            await record_mapping(
                session,
                tenant_id=tenant_id,
                migration_run_id=migration_run_id,
                source_entity_type="auto_attendant",
                source_entity_id=source_id,
                destination_entity_id=source_id,
                idempotency_action="patched_exists",
            )
            return source_id, "patched_exists"

    # Shell create. Two paths:
    #
    # PORTAL path (preferred — Atlantech myvoip 2026-05-26 probe): POST
    # /portal/attendants/add with createuser=1. Creates BOTH the backing
    # user AND the AA shell in one call AND populates the portal-side
    # menu-node defaults that make the AA Designer-editable. Returns
    # the portal-assigned Prompt_NNN via the 302 Location header.
    #
    # V2-API FALLBACK (when portal_writer is None — i.e.
    # ATLANTECH_PORTAL_PASSWORD unset): two-step v2 create (POST /users
    # + POST /autoattendants). This leaves the AA shell unrenderable in
    # the portal Designer — the AA exists at the API level (greeting +
    # routing work) but the Designer click no-ops. Emit a WARNING so
    # the operator knows to recreate the shell by hand if portal
    # editability is needed.
    dest_prompt: str | None = None
    portal_failure: Exception | None = None
    if portal_writer is not None:
        # Re-enabled 2026-06-20 with the corrected scope endpoint
        # (/portal/domains/manage/{D}/{description}). If create still
        # fails for any reason (session expiry, an unhandled bounce,
        # network error), don't crash the migration — emit a warning
        # with the diag and fall back to the v2-API path so the AA at
        # least exists with greeting + routing.
        try:
            dest_prompt = await portal_writer.create_aa_shell(
                destination_domain=dest_domain,
                aa_user=aa_user,
                attendant_name=attendant_name,
            )
        except Exception as exc:
            portal_failure = exc
            emit_warning(
                f"auto_attendant {aa_user}: portal create_aa_shell "
                f"failed ({type(exc).__name__}: {str(exc)[:300]}). "
                "Falling back to v2-API path — AA will be created at "
                "the API level (greeting + keypad routing work) but "
                "the Designer will not render it. MANUAL ACTION: "
                "either fix the portal scraper auth / debug the "
                "session expiry, or recreate the AA by hand in the "
                "destination portal's Attendant Designer if portal "
                "editability is needed."
            )
    if dest_prompt is None and (portal_writer is None or portal_failure is not None):
        if portal_writer is None:
            emit_warning(
                f"auto_attendant {aa_user}: portal writer unconfigured — "
                "creating AA shell via v2 API only. MANUAL ACTION: the "
                "resulting AA shell will NOT be portal-editable (Designer "
                "click no-ops); recreate the AA by hand in the destination "
                "portal if portal editing is needed."
            )
        # The system-aa backing user is skipped by the Step 4 user writer
        # (is_destination_writable=False) — create it here.
        try:
            await destination_client._request_json("GET", user_detail_path(dest_domain, aa_user))
        except NetSapiensNotFound:
            await destination_client._request_json(
                "POST",
                users_path(dest_domain),
                json_body={
                    "synchronous": "yes",
                    "user": aa_user,
                    "name-first-name": auto_attendant.attendant_name or aa_user,
                    "name-last-name": "Auto Attendant",
                    "email-address": f"{aa_user}@{dest_domain}",
                    "user-scope": "Basic User",
                    "service-code": "system-aa",
                },
            )

        payload: dict[str, object] = {
            "attendant-name": auto_attendant.attendant_name,
            "user": aa_user,
        }
        if starting_prompt:
            payload["starting-prompt"] = starting_prompt
        if root is not None and root.time_frame:
            payload["time-frame"] = root.time_frame
        # 2026-06-03: include keypad routing in the v2 POST under the
        # nested ``auto-attendant`` container (matches the wire shape
        # AutoAttendantDetail captures + flattens — see models.py:
        # "The wire shape nests behavior flags + options inside an
        # 'auto-attendant' JSON container"). The portal endpoint that
        # used to set this (createuser=1 + portal /attendants/edit)
        # bounces to /portal/home on our session, so the v2 API path
        # is the only way to land keypad routing automatically.
        if root is not None and root.options:
            aa_container: dict[str, object] = {"options": dict(root.options)}
            if root.flag_3digit_dial:
                aa_container["3-digit-dial-by-extension"] = root.flag_3digit_dial
            if root.flag_no_key_press:
                aa_container["no-key-press"] = root.flag_no_key_press
            if root.flag_unassigned_key_press:
                aa_container["unassigned-key-press"] = root.flag_unassigned_key_press
            payload["auto-attendant"] = aa_container

        create_resp = await destination_client._request_json(
            "POST", auto_attendants_path(dest_domain), json_body=payload
        )

        # The destination assigns its own prompt id — read it from the
        # create response, falling back to a list-and-match.
        dest_prompt = create_resp.get("starting-prompt") if isinstance(create_resp, dict) else None
        if not dest_prompt:
            listing = await destination_client._request_json(
                "GET", auto_attendants_path(dest_domain)
            )
            for item in extract_list(listing, "autoattendants"):
                if item.get("user") == aa_user:
                    dest_prompt = item.get("starting-prompt")
                    break
    if dest_prompt:
        await _write_menu(
            portal_writer=portal_writer,
            dest_domain=dest_domain,
            aa_user=aa_user,
            dest_prompt=str(dest_prompt),
            attendant_name=attendant_name,
            root=root,
        )
        await _write_greeting(
            destination_client=destination_client,
            source_client=source_client,
            source_domain=source_domain,
            dest_domain=dest_domain,
            aa_user=aa_user,
            source_prompt=starting_prompt,
            dest_prompt=str(dest_prompt),
            root=root,
        )

    await record_mapping(
        session,
        tenant_id=tenant_id,
        migration_run_id=migration_run_id,
        source_entity_type="auto_attendant",
        source_entity_id=source_id,
        destination_entity_id=source_id,
        idempotency_action="created",
    )
    return source_id, "created"
