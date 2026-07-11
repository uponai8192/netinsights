"""Phase 3-MVP answer-rule writer per Section 1 §1.2.9.

WRITE_ORDER position 9. Creates a user's call-routing answer rules
on the destination. The orchestrator passes only answer rules owned
by a written (``is_destination_writable``) user.

The 7 heterogeneous action sub-objects (simultaneous-ring,
do-not-disturb, forward-*, call-screening) are captured only in
``raw_response`` (Phase 2-iii kept them undecomposed) — they are
copied verbatim onto the create payload.

Idempotency (D4): a user's rules are keyed by time-frame, so
read-first is a list-and-match on ``time-frame``. NetSapiens
auto-creates a default ``"*"`` rule with every user — when a source
rule matches a pre-existing destination rule, the writer PATCHes it
in place (``PUT .../answerrules/{time-frame}``) with the source
field values rather than leaving the auto-created defaults
(``patched_exists``). Otherwise it POSTs a new rule (``created``).
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.engine.netsapiens.client import NetSapiensClient
from app.engine.netsapiens.errors import (
    NetSapiensAuthError,
    NetSapiensError,
    NetSapiensNotFound,
)
from app.engine.netsapiens.paths import (
    user_answer_rule_detail_path,
    user_answer_rules_path,
)
from app.models.preflight_user_answer_rule import PreflightUserAnswerRule
from app.services.migration._helpers import extract_list, record_mapping
from app.services.migration._warnings import emit_warning

# The action sub-objects a create payload may carry — copied verbatim
# from raw_response when present (each is a {enabled, parameters} dict).
_ACTION_KEYS = (
    "simultaneous-ring",
    "do-not-disturb",
    "forward-always",
    "forward-on-busy",
    "forward-no-answer",
    "forward-on-active",
    "forward-when-unregistered",
    "forward-on-dnd",
    "forward-on-spam-call",
    "call-screening",
    "phone-numbers-to-allow",
    "phone-numbers-to-reject",
)


async def write_answer_rule(
    *,
    session: AsyncSession,
    migration_run_id: UUID,
    tenant_id: UUID,
    dest_domain: str,
    answer_rule: PreflightUserAnswerRule,
    destination_client: NetSapiensClient,
) -> tuple[str, str]:
    """Create (or skip) one destination answer rule. Returns ``(id, action)``.

    The recorded source id is ``{ext}:{ordinal}`` — the per-user
    uniqueness key.
    """
    ext = answer_rule.source_user_ext
    time_frame = answer_rule.source_time_frame_name
    source_id = f"{ext}:{answer_rule.ordinal_priority}"
    path = user_answer_rules_path(dest_domain, ext)

    # The rule's behavior fields. The action sub-objects live only in
    # raw_response (Phase 2-iii kept them undecomposed) — copy verbatim.
    raw = answer_rule.raw_response or {}
    fields: dict[str, object] = {
        "enabled": answer_rule.enabled or raw.get("enabled") or "yes",
        "is-active": answer_rule.is_active,
    }
    for key in _ACTION_KEYS:
        val = raw.get(key)
        if isinstance(val, dict):
            fields[key] = val

    # NetSapiens v2 quirk: the answerrules sub-resource is materialized
    # lazily on first user login. Freshly created users that have never
    # logged in 401 on this endpoint (the API uses 401 where 404 would
    # be correct). Live-surfaced 2026-05-28 on myvoip.myvoip user 200.
    # Skip the rule with a clear MANUAL ACTION warning so a single
    # auth-degraded sub-resource doesn't abort the whole migration —
    # the destination auto-creates a default "*" rule on first login
    # anyway, so the user can still receive calls; only their source-
    # specific routing customizations need a manual re-apply.
    try:
        body = await destination_client._request_json("GET", path)
    except NetSapiensAuthError:
        emit_warning(
            f"answer_rule {source_id}: 401 reading "
            f"/users/{ext}/answerrules — sub-resource not yet "
            f"materialized (user must log in first). Source rule "
            f"NOT migrated. MANUAL ACTION: after the user logs in "
            f"once, re-apply the source's time-frame={time_frame!r} "
            f"answer-rule fields via the destination portal."
        )
        return source_id, "skipped_auth_failed"
    except NetSapiensNotFound:
        # Parent user doesn't exist on the destination. Live-surfaced
        # 2026-06-25 on adrllp.com.myvoip user 220 — the user was
        # captured in preflight but never landed on the destination
        # (cause: separate user-write filter / failure / race). Without
        # this catch the whole migration crashes here; with it, we
        # emit a clear MANUAL ACTION warning and skip the rule so the
        # migration keeps going through the rest of the entities.
        emit_warning(
            f"answer_rule {source_id}: parent user {ext!r} not found "
            f"on destination (GET /users/{ext}/answerrules returned "
            f"404). Source rule NOT migrated. MANUAL ACTION: verify "
            f"the user exists on the destination; if it does not, "
            f"determine why the user write was skipped/failed and "
            f"re-create the user, then re-apply the source's "
            f"time-frame={time_frame!r} answer-rule fields by hand."
        )
        return source_id, "skipped_user_missing"
    for item in extract_list(body, "answerrules"):
        if item.get("time-frame") == time_frame:
            # The rule already exists (commonly the auto-created "*"
            # default) — PATCH it with the source field values so the
            # source-specific settings (e.g. enabled="no") are applied.
            await destination_client._request_json(
                "PUT",
                user_answer_rule_detail_path(dest_domain, ext, time_frame),
                json_body=fields,
            )
            await record_mapping(
                session,
                tenant_id=tenant_id,
                migration_run_id=migration_run_id,
                source_entity_type="answer_rule",
                source_entity_id=source_id,
                destination_entity_id=time_frame,
                idempotency_action="patched_exists",
            )
            return source_id, "patched_exists"

    try:
        await destination_client._request_json(
            "POST", path, json_body={"synchronous": "yes", "time-frame": time_frame, **fields}
        )
    except NetSapiensNotFound:
        # Parent user 404 on POST — same root cause as the GET 404
        # branch above. The GET sometimes returns 200/empty even for a
        # missing user (endpoint quirk), so we re-check here. Skip with
        # the same MANUAL ACTION warning rather than crashing the run.
        emit_warning(
            f"answer_rule {source_id}: parent user {ext!r} not found "
            f"on destination (POST /users/{ext}/answerrules returned "
            f"404). Source rule NOT migrated. MANUAL ACTION: verify "
            f"the user exists on the destination; if it does not, "
            f"determine why the user write was skipped/failed and "
            f"re-create the user, then re-apply the source's "
            f"time-frame={time_frame!r} answer-rule fields by hand."
        )
        return source_id, "skipped_user_missing"
    except NetSapiensError as exc:
        # 409 means the row already exists on the destination but the
        # read-first list GET didn't surface it (same per-tab listing
        # quirk we saw on /addresses — fix shipped in ba7aec6).
        # Live-surfaced on fontainmechanical.com.mv 2026-05-26 (user
        # 333 answer_rule re-create). The 409 IS proof of existence;
        # PATCH the rule with our field values so the source-specific
        # settings still apply, then record as patched_exists.
        if exc.status_code == 409:
            await destination_client._request_json(
                "PUT",
                user_answer_rule_detail_path(dest_domain, ext, time_frame),
                json_body=fields,
            )
            await record_mapping(
                session,
                tenant_id=tenant_id,
                migration_run_id=migration_run_id,
                source_entity_type="answer_rule",
                source_entity_id=source_id,
                destination_entity_id=time_frame,
                idempotency_action="patched_exists",
            )
            return source_id, "patched_exists"
        raise
    await record_mapping(
        session,
        tenant_id=tenant_id,
        migration_run_id=migration_run_id,
        source_entity_type="answer_rule",
        source_entity_id=source_id,
        destination_entity_id=time_frame,
        idempotency_action="created",
    )
    return source_id, "created"
