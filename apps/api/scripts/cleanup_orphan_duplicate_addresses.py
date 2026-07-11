#!/usr/bin/env python3
"""One-off cleanup for orphan + physical-duplicate addresses left on
the destination after the 2026-05-25/26 myvoip migration runs.

Resolves the destination credential from a preflight_run_id (same
way migrate_domain_review does), then DELETEs the specific address
IDs passed via --ids. Idempotent — already-deleted ids surface as
404s and continue.

Usage from apps/api/:
  AWS_DEFAULT_REGION=us-east-2 PGPASSWORD=migrator uv run python \\
    scripts/cleanup_orphan_duplicate_addresses.py \\
    --preflight-run-id ed2e1ca7-4b70-47c4-836e-dba6f81e6607 \\
    --ids a-6944015d3b0f5 a-6978c1710273a a-694578543afeb \\
          a-698f44113e2c5 a-6991f1baec1f2 a-699c6f9c22938 \\
          a-69a04eb19f42c a-69a593a796cac a-69caa1cf26613 \\
          a-69caa21e7a091
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select

from app.cache import get_redis
from app.db.session import async_session_factory
from app.db.tenant_context import current_tenant_id_var
from app.engine.netsapiens.client import NetSapiensClient
from app.engine.netsapiens.errors import NetSapiensError, NetSapiensNotFound
from app.engine.netsapiens.paths import address_path
from app.models.domain_mapping import DomainMapping
from app.models.preflight_run import PreflightRun


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Delete listed address IDs on the destination domain")
    p.add_argument("--preflight-run-id", required=True, type=UUID)
    p.add_argument("--ids", nargs="+", required=True, help="Address IDs to DELETE")
    return p.parse_args()


async def main() -> int:
    args = parse_args()

    async with async_session_factory() as session:
        run = await session.scalar(
            select(PreflightRun)
            .where(PreflightRun.id == args.preflight_run_id)
            .execution_options(skip_tenant_scoping=True)
        )
        if run is None:
            print(f"ERROR: preflight_run {args.preflight_run_id} not found", file=sys.stderr)
            return 2
        mapping = await session.scalar(
            select(DomainMapping)
            .where(DomainMapping.id == run.mapping_id)
            .execution_options(skip_tenant_scoping=True)
        )
        if mapping is None or mapping.destination_credential_id is None:
            print(
                f"ERROR: mapping {run.mapping_id} missing destination_credential_id",
                file=sys.stderr,
            )
            return 2

        current_tenant_id_var.set(mapping.tenant_id)
        dest_domain = mapping.destination_domain
        client = await NetSapiensClient.from_credential(
            mapping.destination_credential_id, session, get_redis()
        )

        print(f"Deleting {len(args.ids)} address(es) on {dest_domain}:")
        failures: list[str] = []
        for addr_id in args.ids:
            path = address_path(dest_domain, addr_id)
            try:
                await client._request_json("DELETE", path)
                print(f"  OK     {addr_id}")
            except NetSapiensNotFound:
                print(f"  404    {addr_id}  (already gone)")
            except NetSapiensError as exc:
                print(f"  FAIL   {addr_id}  {exc.status_code}: {exc}")
                failures.append(addr_id)
            except Exception as exc:
                print(f"  ERROR  {addr_id}  {type(exc).__name__}: {exc}")
                failures.append(addr_id)

        if failures:
            print(f"\n{len(failures)} failure(s): {', '.join(failures)}", file=sys.stderr)
            return 1
        print("\nAll done.")
        return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
