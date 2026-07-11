"""Phase 3-MVP dial-rule writer per Section 1 §1.2.5.

WRITE_ORDER position 14 (LAST) — so call_queue/auto_attendant
auto-generated ``queue_X`` / AA rules already exist on the
destination by the time this writer runs and any drift can be
detected (though not fixed via the API; see below).

Idempotency (D4): dial-rule ids are destination-assigned, so
read-first is a list-and-match on ``dial-rule-matching-to-uri`` —
the rule's primary digit-match key. The plan's auto-created seed
rule is naturally skipped when a source rule shares its match.

Drift recovery (operator-confirmed 2026-06-18 on 123medical):
Atlantech's reseller policy silently no-ops both PUT and DELETE
to ``/dialrules/{id}`` — requests return 2xx (200/202) but the
stored row stays unchanged. POST to the collection works for
creating fresh rules, so the supported operator workflow is to
nuke the destination domain and re-migrate. When the writer
detects stale host translation on an existing rule it cannot
fix in-place, it emits a MANUAL ACTION warning naming the rule
+ the wanted values and records ``skipped_exists`` (rather than
lying about a write that the reseller policy will discard).
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.engine.netsapiens.client import NetSapiensClient
from app.engine.netsapiens.errors import NetSapiensError
from app.engine.netsapiens.paths import dial_rules_path
from app.models.preflight_dial_rule import PreflightDialRule
from app.services.migration._helpers import (
    extract_list,
    record_mapping,
    translate_dial_rule_host,
)
from app.services.migration._warnings import emit_warning


def _norm_host(value: object) -> str:
    """Normalize a dial-rule host field for drift comparison —
    empty/None collapse, case-insensitive, whitespace-stripped."""
    if value is None:
        return ""
    return str(value).strip().lower()


async def write_dial_rule(
    *,
    session: AsyncSession,
    migration_run_id: UUID,
    tenant_id: UUID,
    source_domain: str,
    dest_domain: str,
    dial_rule: PreflightDialRule,
    destination_client: NetSapiensClient,
) -> tuple[str, str]:
    """Create (or skip) one destination dial rule. Returns ``(to_uri, action)``.

    The destination dial plan is the in-domain plan (named after the
    destination domain); ``dial_rules_path`` carries the domain name
    in both path segments.
    """
    path = dial_rules_path(dest_domain)
    to_uri = dial_rule.dial_rule_matching_to_uri or ""

    dest_host, dest_host_warning = translate_dial_rule_host(
        dial_rule.dial_rule_translation_destination_host,
        source_domain=source_domain,
        dest_domain=dest_domain,
    )
    src_host, src_host_warning = translate_dial_rule_host(
        dial_rule.dial_rule_translation_source_host,
        source_domain=source_domain,
        dest_domain=dest_domain,
    )
    for w in (dest_host_warning, src_host_warning):
        if w:
            emit_warning(f"dial_rule {dial_rule.source_dialrule_id}: {w}")

    body = await destination_client._request_json("GET", path)
    for item in extract_list(body, "dialrules"):
        if item.get("dial-rule-matching-to-uri") != to_uri:
            continue
        # Drift detection: only ACT (warn) when WE have a meaningful
        # translated value AND it differs from what's there. Empty /
        # None on the source means "source didn't have one" — silent
        # skip is correct (don't pretend we'd wipe the destination's
        # macro / operator-customized literal).
        existing_dest = item.get("dial-rule-translation-destination-host")
        existing_src = item.get("dial-rule-translation-source-host")
        wants_dest = bool(dest_host) and _norm_host(dest_host) != _norm_host(existing_dest)
        wants_src = bool(src_host) and _norm_host(src_host) != _norm_host(existing_src)
        if wants_dest or wants_src:
            rule_id = item.get("dialrule") or item.get("id") or to_uri
            emit_warning(
                f"dial_rule {dial_rule.source_dialrule_id}: existing rule "
                f"{rule_id!r} on destination has stale host translation "
                f"(dest={existing_dest!r} src={existing_src!r}) — "
                f"Atlantech's reseller policy silently no-ops PUT and DELETE "
                f"on /dialrules/{{id}}, so we cannot fix in-place. MANUAL "
                f"ACTION: in the destination portal, either edit this rule "
                f"to set destination-host={dest_host!r} "
                f"source-host={src_host!r}, or delete the entire destination "
                f"domain and re-run the migration so the rule is POSTed "
                f"fresh with the correct values."
            )
        await record_mapping(
            session,
            tenant_id=tenant_id,
            migration_run_id=migration_run_id,
            source_entity_type="dial_rule",
            source_entity_id=dial_rule.source_dialrule_id,
            destination_entity_id=to_uri,
            idempotency_action="skipped_exists",
        )
        return to_uri, "skipped_exists"

    payload: dict[str, object] = {
        "synchronous": "yes",
        "dial-rule-matching-to-uri": to_uri,
        "dial-rule-translation-destination-user": (
            dial_rule.dial_rule_translation_destination_user or ""
        ),
    }
    # Optional routing + source-rewrite fields — only set when the
    # source captured them. ``dial-rule-matching-from-uri`` is the
    # composite match field; the structured column captures only the
    # decomposed ``from-user`` part, so the composite is read from
    # raw_response (defaults to "*" when absent).
    raw = dial_rule.raw_response or {}
    _optional = {
        "dial-rule-application": dial_rule.dial_rule_application,
        "dial-rule-parameter": dial_rule.dial_rule_parameter,
        "dial-rule-matching-from-uri": raw.get("dial-rule-matching-from-uri"),
        "dial-rule-translation-destination-host": dest_host,
        "dial-rule-translation-source-name": dial_rule.dial_rule_translation_source_name,
        "dial-rule-translation-source-user": dial_rule.dial_rule_translation_source_user,
        "dial-rule-translation-source-host": src_host,
        "dial-rule-description": dial_rule.dial_rule_description,
        "enabled": dial_rule.enable,
    }
    for key, val in _optional.items():
        if val:
            payload[key] = val

    try:
        await destination_client._request_json("POST", path, json_body=payload)
    except NetSapiensError as exc:
        # 409 means the rule already exists on the destination but the
        # read-first list GET didn't surface it — same per-tab listing
        # quirk we hit on /addresses (ba7aec6) and /users/{ext}/answerrules
        # (80ecaae). Live-surfaced on 24-7fireprotection.com 2026-05-27.
        # Treat as skipped_exists; the source's content has already been
        # captured into preflight, the destination row is presumably
        # already correct from a prior run.
        if exc.status_code == 409:
            await record_mapping(
                session,
                tenant_id=tenant_id,
                migration_run_id=migration_run_id,
                source_entity_type="dial_rule",
                source_entity_id=dial_rule.source_dialrule_id,
                destination_entity_id=to_uri,
                idempotency_action="skipped_exists",
            )
            return to_uri, "skipped_exists"
        raise
    await record_mapping(
        session,
        tenant_id=tenant_id,
        migration_run_id=migration_run_id,
        source_entity_type="dial_rule",
        source_entity_id=dial_rule.source_dialrule_id,
        destination_entity_id=to_uri,
        idempotency_action="created",
    )
    return to_uri, "created"
