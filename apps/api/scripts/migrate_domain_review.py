#!/usr/bin/env python3
"""Phase 3-MVP migration WRAPPER with review banner + typed-domain
confirmation gate.

The bare migrate_domain.py CLI takes a preflight_run_id + tenant_id and
runs. This wrapper bakes in the safety discipline a no-rollback live
write deserves:

  1. Resolves tenant_id from the preflight_run_id automatically
     (no separate psql lookup; eliminates the "wrong tenant_id"
     foot-gun).
  2. Prints a review banner BEFORE any action, showing:
     - Run status / wall-time / warning summary by severity
     - Source domain vs. destination domain (the typed-confirmation
       target — catches naming mistakes like .mv → .myvoip).
     - Destination credential label + provisioning_core_server status
       (flagged RED when unset — "migration succeeds but phones go
       dark" failure mode).
     - Tenant default_voicemail_pin (override vs. preserve-per-user).
     - Entity counts from preflight (eyeball-check against expected).
     - First N MANUAL ACTION warnings (the operator-visible ones).
  3. Three modes:
     - default (no flag): review-only. Prints banner and exits.
       No DB write, no destination write, no migration_runs row.
     - --dry-run: review banner + invokes migrate_domain.py --dry-run
       (validates the chain, writes a migration_runs row marked dry,
       NO destination writes).
     - --commit: review banner + typed-destination-domain confirmation
       prompt + invokes migrate_domain.py (REAL writes). Mismatched
       confirmation aborts. The typed prompt is the CLI equivalent
       of the Phase 4 destructive-action discipline.

Run from apps/api as: uv run python scripts/migrate_domain_review.py
<preflight_run_id> [--dry-run | --commit]

This is host-side code; the script does not need to ship in the
container image. (And cannot — the Dockerfile only copies app/ +
alembic/, not scripts/, as of commit 83832a8.)
"""

from __future__ import annotations

import argparse
import asyncio
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

# Invoked as a script path (uv run python scripts/...), so apps/api
# isn't on sys.path — add it for the `app` package imports.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import func, select

from app.db.session import async_session_factory
from app.db.tenant_context import current_tenant_id_var
from app.models.domain_mapping import DomainMapping
from app.models.platform_credential import PlatformCredential
from app.models.preflight_address import PreflightAddress
from app.models.preflight_address_reference import PreflightAddressReference
from app.models.preflight_auto_attendant import PreflightAutoAttendant
from app.models.preflight_auto_attendant_menu_node import (
    PreflightAutoAttendantMenuNode,
)
from app.models.preflight_call_queue import PreflightCallQueue
from app.models.preflight_call_queue_agent import PreflightCallQueueAgent
from app.models.preflight_dial_rule import PreflightDialRule
from app.models.preflight_phone import PreflightPhone
from app.models.preflight_phone_number import PreflightPhoneNumber
from app.models.preflight_run import PreflightRun
from app.models.preflight_time_frame import PreflightTimeFrame
from app.models.preflight_user import PreflightUser
from app.models.preflight_user_answer_rule import PreflightUserAnswerRule
from app.models.preflight_user_device import PreflightUserDevice
from app.models.tenant import Tenant

# Per-table count helpers expressed as (display label, ORM model). The
# order matches the typical 14-step write order so the banner reads
# top-down like a migration would execute it.
_ENTITY_TABLES: list[tuple[str, type]] = [
    ("Addresses", PreflightAddress),
    ("Time frames", PreflightTimeFrame),
    ("Phone numbers", PreflightPhoneNumber),
    ("Dial rules", PreflightDialRule),
    ("Users", PreflightUser),
    ("Answer rules", PreflightUserAnswerRule),
    ("Auto attendants", PreflightAutoAttendant),
    ("AA menu nodes", PreflightAutoAttendantMenuNode),
    ("Call queues", PreflightCallQueue),
    ("Queue agents", PreflightCallQueueAgent),
    ("Phones", PreflightPhone),
    ("User devices", PreflightUserDevice),
    ("Address references", PreflightAddressReference),
]


# ANSI colors for the banner. Operators run this in a terminal — color
# gives the eye an anchor for the items most worth checking. Falls back
# to no-op when stdout isn't a tty.
def _c(code: str, s: str) -> str:
    if not sys.stdout.isatty():
        return s
    return f"\033[{code}m{s}\033[0m"


def _red(s: str) -> str:
    return _c("31;1", s)


def _green(s: str) -> str:
    return _c("32;1", s)


def _yellow(s: str) -> str:
    return _c("33;1", s)


def _bold(s: str) -> str:
    return _c("1", s)


def _dim(s: str) -> str:
    return _c("2", s)


@dataclass
class ReviewSummary:
    preflight_run_id: UUID
    tenant_id: UUID
    tenant_name: str
    default_voicemail_pin: str | None
    run_status: str
    run_error_message: str | None
    source_domain: str
    destination_domain: str
    dest_cred_id: UUID | None
    dest_cred_label: str | None
    dest_cred_provisioning_core_server: str | None
    counts: dict[str, int]
    warnings_by_severity: dict[str, int]
    manual_action_warnings: list[dict]  # the first N for display


async def fetch_review(pf_run_id: UUID) -> ReviewSummary:
    """Pulls everything the banner needs in one session. Uses
    skip_tenant_scoping until tenant context is known, then sets it
    so count queries auto-filter."""
    async with async_session_factory() as session:
        run = await session.scalar(
            select(PreflightRun)
            .where(PreflightRun.id == pf_run_id)
            .execution_options(skip_tenant_scoping=True)
        )
        if run is None:
            raise SystemExit(_red(f"ERROR: preflight_run {pf_run_id} not found"))

        mapping = await session.scalar(
            select(DomainMapping)
            .where(DomainMapping.id == run.mapping_id)
            .execution_options(skip_tenant_scoping=True)
        )
        if mapping is None:
            raise SystemExit(
                _red(f"ERROR: preflight_run references mapping {run.mapping_id} which is missing")
            )

        tenant = await session.scalar(
            select(Tenant)
            .where(Tenant.id == mapping.tenant_id)
            .execution_options(skip_tenant_scoping=True)
        )
        if tenant is None:
            raise SystemExit(_red(f"ERROR: tenant {mapping.tenant_id} not found"))

        dest_cred: PlatformCredential | None = None
        if mapping.destination_credential_id is not None:
            dest_cred = await session.scalar(
                select(PlatformCredential)
                .where(PlatformCredential.id == mapping.destination_credential_id)
                .execution_options(skip_tenant_scoping=True)
            )

        # Now we know the tenant — set the context so entity counts use
        # the auto-tenant filter. The preflight_run_id FK on each row
        # also bounds the count to this specific run, so the tenant
        # filter is mostly defense-in-depth here.
        current_tenant_id_var.set(mapping.tenant_id)

        counts: dict[str, int] = {}
        for label, model in _ENTITY_TABLES:
            stmt = (
                select(func.count()).select_from(model).where(model.preflight_run_id == pf_run_id)
            )
            n = await session.scalar(stmt) or 0
            counts[label] = int(n)

        warnings = list(run.warnings or [])
        sev_counter: Counter[str] = Counter((w.get("severity") or "unknown") for w in warnings)
        manual_actions = [
            w for w in warnings if (w.get("severity") or "").lower() in ("manual_action", "error")
        ][:10]

        return ReviewSummary(
            preflight_run_id=pf_run_id,
            tenant_id=mapping.tenant_id,
            tenant_name=tenant.name,
            default_voicemail_pin=tenant.default_user_password,  # see note below
            run_status=run.status,
            run_error_message=run.error_message,
            source_domain=mapping.source_domain,
            destination_domain=mapping.destination_domain,
            dest_cred_id=mapping.destination_credential_id,
            dest_cred_label=(dest_cred.label if dest_cred is not None else None),
            dest_cred_provisioning_core_server=(
                dest_cred.provisioning_core_server if dest_cred is not None else None
            ),
            counts=counts,
            warnings_by_severity=dict(sev_counter),
            manual_action_warnings=manual_actions,
        )


def print_banner(s: ReviewSummary) -> None:
    """The review banner. Operators run this in a terminal — the
    landmines (red items) are deliberately styled so the eye finds them
    in a 30-line block."""
    bar = "=" * 72
    print()
    print(_bold(bar))
    print(_bold(f" PHASE 3-MVP MIGRATION REVIEW · preflight_run {s.preflight_run_id}"))
    print(_bold(bar))

    # Run state. If status != completed, refuse to proceed (the writer
    # also bails, but flagging here avoids surprising the operator).
    status_color = _green if s.run_status == "completed" else _red
    print(f"  Run status:        {status_color(s.run_status)}")
    if s.run_error_message:
        print(f"  Run error:         {_red(s.run_error_message)}")

    print()
    print(_bold("  Target identity"))
    print(f"    Tenant:                  {s.tenant_name}  {_dim('(' + str(s.tenant_id) + ')')}")
    print(f"    Source domain:           {s.source_domain}")
    print(
        f"    Destination domain:      {_bold(s.destination_domain)}  "
        f"{_dim('← typed-confirmation target on --commit')}"
    )
    if s.dest_cred_label is None:
        print(
            f"    Destination credential:  {_red('UNSET')} "
            f"{_dim('— writer will fail; configure the mapping first')}"
        )
    else:
        print(f"    Destination credential:  {s.dest_cred_label}")
        if s.dest_cred_provisioning_core_server is None:
            print(
                f"    Provisioning proxy:      {_red('UNSET')}  "
                f"{_dim('← migrated phones WILL NOT register against destination')}"
            )
        else:
            print(f"    Provisioning proxy:      {_green(s.dest_cred_provisioning_core_server)}")

    # default_user_password is the field tenant_settings.py renamed
    # default_voicemail_pin to during Phase 1.4d. Show it under both
    # interpretations so operators recognize it under either name.
    pin = s.default_voicemail_pin
    if pin is None or pin == "":
        pin_display = _yellow("(NULL — preserve per-user PIN)")
    else:
        pin_display = _yellow(f"OVERRIDE → '{pin}'")
    print(f"    Tenant default password: {pin_display}")

    print()
    print(_bold("  Entity counts (preflight capture)"))
    for label, n in s.counts.items():
        marker = "  " if n == 0 else "✓ "
        print(f"    {marker}{label:24s} {n}")

    print()
    sev_total = sum(s.warnings_by_severity.values())
    if sev_total == 0:
        print(_bold("  Warnings: ") + _green("none"))
    else:
        sev_summary = ", ".join(f"{sev}={n}" for sev, n in sorted(s.warnings_by_severity.items()))
        print(_bold(f"  Warnings: {sev_total}  ({sev_summary})"))
        if s.manual_action_warnings:
            print(_red("  Manual-action warnings (first 10):"))
            for w in s.manual_action_warnings:
                code = w.get("warning_code", "?")
                ent = w.get("entity_id", "?")
                msg = w.get("message", "")
                print(f"    [{w.get('severity')}] {code} ({ent}): {msg}")
        else:
            print(
                _dim(
                    "  No manual-action warnings; only info/warning level. "
                    "Full list lives in preflight_runs.warnings JSONB."
                )
            )

    print(_bold(bar))
    print()


def confirm_destination(expected: str) -> bool:
    """Type-the-destination-domain confirmation. CLI equivalent of the
    Phase 4 typed-destination-domain discipline. Whitespace-trimmed
    case-sensitive compare — domain names ARE case-sensitive in the
    NetSapiens v2 path discipline (banked in HANDOFF)."""
    print(_red("LIVE WRITE CONFIRMATION REQUIRED") + _dim("  (no rollback; ctrl-c to abort)"))
    print(f"  Type the destination domain exactly to proceed: {_bold(expected)}")
    try:
        typed = input("  > ").strip()
    except (KeyboardInterrupt, EOFError):
        print(_yellow("\n  Aborted at confirmation prompt."))
        return False
    if typed != expected:
        print(_red(f"  MISMATCH (you typed '{typed}'). Aborting."))
        return False
    print(_green("  Confirmed. Proceeding with live write."))
    return True


def invoke_migrate_cli(
    *,
    tenant_id: UUID,
    preflight_run_id: UUID,
    dry_run: bool,
) -> int:
    """Shell out to the original migrate_domain.py. We do NOT call
    run_migration() directly here — the existing CLI has its own
    output formatting + DB-row persistence that's well-tested; the
    wrapper's job is solely the review banner + the confirmation
    gate."""
    cli_path = Path(__file__).parent / "migrate_domain.py"
    cmd = [
        sys.executable,
        str(cli_path),
        "--tenant-id",
        str(tenant_id),
        "--preflight-run-id",
        str(preflight_run_id),
    ]
    if dry_run:
        cmd.append("--dry-run")
    print(_dim(f"  $ {' '.join(cmd)}"))
    print()
    return subprocess.call(cmd)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=(
            "Phase 3-MVP migration wrapper. Default mode is review-only "
            "(no writes anywhere). Use --dry-run to validate the chain "
            "or --commit to perform the live write (typed-destination "
            "confirmation required)."
        )
    )
    p.add_argument(
        "preflight_run_id",
        type=UUID,
        help="UUID of the preflight_run to review / dry-run / commit from",
    )
    mode = p.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="After the review banner, invoke migrate_domain.py --dry-run",
    )
    mode.add_argument(
        "--commit",
        action="store_true",
        help=(
            "After the review banner and a typed-destination-domain "
            "confirmation prompt, invoke migrate_domain.py for REAL "
            "destination writes (no rollback)"
        ),
    )
    return p.parse_args()


async def main() -> int:
    args = parse_args()
    summary = await fetch_review(args.preflight_run_id)
    print_banner(summary)

    if summary.run_status != "completed":
        print(
            _red(
                f"REFUSING TO PROCEED: preflight_run.status is "
                f"{summary.run_status!r}, not 'completed'. "
                "Re-capture and verify success first."
            )
        )
        return 2

    # Catch literal-placeholder pastes like "<destination-domain>" before
    # the typed-confirmation gate (operator would otherwise have to type
    # the brackets back to match). Real NS domains never contain < or >.
    if "<" in summary.destination_domain or ">" in summary.destination_domain:
        print(
            _red(
                f"REFUSING TO PROCEED: destination_domain {summary.destination_domain!r} "
                "contains angle brackets — looks like a literal-placeholder paste. "
                "Fix the mapping row's destination_domain to the real value first."
            )
        )
        return 2

    if not args.dry_run and not args.commit:
        print(_dim("Review-only mode. Re-run with --dry-run or --commit to act."))
        return 0

    if args.commit:
        if summary.dest_cred_id is None:
            print(
                _red(
                    "REFUSING TO PROCEED: mapping has no destination_credential_id. "
                    "Configure it on the mapping first."
                )
            )
            return 2
        if summary.dest_cred_provisioning_core_server is None:
            print(
                _yellow(
                    "WARNING: destination credential has no "
                    "provisioning_core_server set. Migrated phones will not "
                    "register against the destination platform."
                )
            )
            try:
                ack = input("  Acknowledge and continue anyway? [type 'yes' to proceed] > ").strip()
            except (KeyboardInterrupt, EOFError):
                print(_yellow("\n  Aborted."))
                return 1
            if ack.lower() != "yes":
                print(_yellow("  Aborted."))
                return 1
        if not confirm_destination(summary.destination_domain):
            return 1

    return invoke_migrate_cli(
        tenant_id=summary.tenant_id,
        preflight_run_id=summary.preflight_run_id,
        dry_run=args.dry_run,
    )


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
