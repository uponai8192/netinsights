#!/usr/bin/env python3
"""Phase 3-MVP migration CLI per Section 1 D9 LOCKED.

Usage:
  cd apps/api
  uv run python scripts/migrate_domain.py \
    --tenant-id <UUID> \
    --preflight-run-id <UUID> \
    [--dry-run]

Resolves the migration target from the preflight run:
  preflight_run -> mapping -> source_domain + destination credential.

Produces:
  - Real-time stdout progress per entity type
  - Final D8 validation report (human summary + full JSON) to stdout
  - A migration_runs row with status + report persisted in the DB
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from uuid import UUID

# Invoked as a script path (uv run python scripts/migrate_domain.py),
# so apps/api is not on sys.path — add it for the `app` package imports.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.cache import get_redis
from app.db.session import async_session_factory
from app.db.tenant_context import current_tenant_id_var
from app.services.migration import run_migration


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Migrate a NetSapiens domain from source to destination"
    )
    parser.add_argument("--tenant-id", required=True, type=UUID, help="Tenant UUID")
    parser.add_argument(
        "--preflight-run-id",
        required=True,
        type=UUID,
        help="PreflightRun UUID to use as source data (per D12)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Validate without writing to the destination",
    )
    return parser.parse_args()


async def _run(args: argparse.Namespace) -> None:
    print("Migration starting")
    print(f"  tenant:        {args.tenant_id}")
    print(f"  preflight-run: {args.preflight_run_id}")
    print(f"  dry-run:       {args.dry_run}")
    print()

    current_tenant_id_var.set(args.tenant_id)

    async with async_session_factory() as session:
        redis = get_redis()
        try:
            migration_run = await run_migration(
                session=session,
                redis=redis,
                tenant_id=args.tenant_id,
                preflight_run_id=args.preflight_run_id,
                dry_run=args.dry_run,
            )
        except Exception as exc:
            print(f"\nFATAL: {type(exc).__name__}: {exc}", file=sys.stderr)
            sys.exit(1)

        # The orchestrator commits nothing — persist the run + report.
        await session.commit()

        print(f"\nMigration {migration_run.status.upper()}")
        print(f"  migration_run_id: {migration_run.id}")

        report = migration_run.report or {}
        print(f"  source:      {report.get('source_domain', '?')}")
        print(f"  destination: {report.get('destination_domain', '?')}")
        print(f"  duration:    {report.get('duration_seconds', '?')}s")
        print()
        print("Entity counts:")
        for entity, c in report.get("entity_counts", {}).items():
            if c.get("source", 0) > 0:
                print(
                    f"  {entity:<20s} "
                    f"src={c['source']} created={c['created']} "
                    f"skipped={c['skipped']} patched={c.get('patched', 0)} "
                    f"failed={c['failed']}"
                )

        if report.get("warnings"):
            print(f"\nWarnings ({len(report['warnings'])}):")
            for w in report["warnings"]:
                print(f"  - {w}")
        if report.get("errors"):
            print(f"\nErrors ({len(report['errors'])}):")
            for e in report["errors"]:
                print(f"  - {e}")

        print("\n--- Full JSON report ---")
        print(json.dumps(report, indent=2, default=str))

        if migration_run.status == "failed":
            sys.exit(1)


def main() -> None:
    asyncio.run(_run(parse_args()))


if __name__ == "__main__":
    main()
