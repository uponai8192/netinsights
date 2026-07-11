"""Topological entity write order per Section 1 D5 LOCKED.

Each entity is created strictly AFTER every entity it references.
The orchestrator iterates this tuple in order; each step writes ALL
rows of that entity type before proceeding to the next.

Banked uncertainty (§1.6): dial_plan ↔ user circular reference. A
two-pass write fallback (create dial_plan without the user ref,
PATCH after users exist) may be required at Step 4 implementation
time.
"""

from __future__ import annotations

from typing import Final

WRITE_ORDER: Final[tuple[str, ...]] = (
    "domain",
    "address",
    "time_frame",
    "dial_plan",
    "user",
    "phone_number",
    "device",
    "voicemail_greeting",
    "answer_rule",
    "call_queue",
    "queue_agent",
    "auto_attendant",
    "aa_menu_node",
    "audio_prompt",
    # 2026-06-17: dial_rule moved from position 5 (right after
    # dial_plan) to LAST. Reason: call_queue + auto_attendant
    # writers auto-generate ``queue_X`` / AA dial rules on the
    # destination when the queue/AA is created, with a hardcoded
    # ``destination-host = [*]``. With dial_rule at step 5 those
    # auto-generated rules overwrite our migrated rules' host
    # translation (operator-flagged 2026-06-17 on 123medicaltransport:
    # ``queue_2000`` etc. landed with [*] instead of the translated
    # ``.myvoip`` value). Running dial_rule LAST means the writer's
    # read-first finds the auto-generated rules and the drift-PUT
    # (16cba92) replaces ``[*]`` with the translated literal.
    "dial_rule",
)
