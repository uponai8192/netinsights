"""One-time backfill: recompose ``destination_domain`` for mappings
captured before the 2026-06-26 capture-path fix.

Pre-fix: capture left ``destination_domain = source_domain`` because
``ensure_mapping_from_default`` didn't compose the postscript. Operators
hand-edited every captured mapping to flip ``same_domain_name=False``
and type the resolved destination.

This script identifies the pre-fix rows (``same_domain_name=True AND
postscript_strategy='override'`` — the exact shape capture wrote), reads
the source credential's ``default_source_postscript`` +
``default_destination_postscript``, and recomposes
``destination_domain`` via the SAME helper the capture path uses
(``compose_destination_domain``) so the two can't drift.

Rows where ``same_domain_name=False`` are left alone — those are either
hand-edited mappings already in the resolved shape, OR future captures
done after the fix is live, both of which are correct as-is. Rows where
recomposition would yield the same value (e.g. credential has
``default_source_postscript=NULL`` and the source has no postscript to
strip — abcref under .myvoip) are also skipped: the destination would
be ``source + postscript`` which differs from ``source`` only when
``postscript_strategy='override'``, so the same-name check below also
serves as the no-op filter.

Usage (from apps/api/):
    uv run python -m scripts.backfill_default_mapping_destination --dry-run
    uv run python -m scripts.backfill_default_mapping_destination --commit

Safe to re-run: only touches rows where the composed destination differs
from the current destination_domain. Already-correct rows are skipped.

NOTE: the audit_log is intentionally NOT written here — this is a
one-time data migration, not an operator action. If you need an audit
trail, capture the SELECT output below and the script output before/after.
"""

from __future__ import annotations

import argparse
import sys

from sqlalchemy import create_engine, text

from app.config import settings
from app.services.domain_mappings import compose_destination_domain


def _sync_db_url() -> str:
    return settings.database_url.replace("+asyncpg", "+psycopg", 1)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would change. No writes.",
    )
    group.add_argument(
        "--commit",
        action="store_true",
        help="Apply the recomposition. Idempotent and safe to re-run.",
    )
    args = parser.parse_args()

    engine = create_engine(_sync_db_url())

    # Pull every candidate row + its source credential's default postscript
    # config. The candidate shape is exactly what pre-fix capture wrote:
    # same_domain_name=True AND postscript_strategy='override'.
    select_sql = text(
        """
        SELECT
            dm.id,
            dm.tenant_id,
            dm.source_domain,
            dm.destination_domain,
            dm.source_postscript AS dm_source_postscript,
            dm.destination_postscript AS dm_destination_postscript,
            pc.default_source_postscript AS cred_source_postscript,
            pc.default_destination_postscript AS cred_destination_postscript
        FROM domain_mappings dm
        JOIN platform_credentials pc ON pc.id = dm.source_credential_id
        WHERE dm.deleted_at IS NULL
          AND dm.same_domain_name = TRUE
          AND dm.postscript_strategy = 'override'
        ORDER BY dm.created_at
        """
    )

    update_sql = text(
        """
        UPDATE domain_mappings
        SET destination_domain = :destination_domain,
            same_domain_name = FALSE,
            source_postscript = :source_postscript,
            updated_at = NOW()
        WHERE id = :id
        """
    )

    touched = 0
    skipped_already_correct = 0
    skipped_no_credential_default = 0
    rows_examined = 0

    with engine.begin() as conn:
        rows = conn.execute(select_sql).mappings().all()
        rows_examined = len(rows)

        for row in rows:
            # Prefer the credential's default_destination_postscript over
            # whatever is on the mapping row (the row's value can be stale
            # if the operator changed the credential default after
            # capture). Source-postscript follows the same precedence.
            dest_postscript = row["cred_destination_postscript"] or row["dm_destination_postscript"]
            source_postscript = row["cred_source_postscript"] or row["dm_source_postscript"]

            if not dest_postscript:
                # Credential has 'override' strategy on the mapping but
                # no destination_postscript anywhere — can't compose.
                # Surface so the operator can investigate.
                skipped_no_credential_default += 1
                print(
                    f"  SKIP {row['source_domain']}: no destination_postscript "
                    f"on mapping OR credential (rule misconfigured)"
                )
                continue

            composed = compose_destination_domain(
                source_domain=row["source_domain"],
                source_postscript=source_postscript,
                destination_postscript=dest_postscript,
                postscript_strategy="override",
            )

            if composed == row["destination_domain"]:
                skipped_already_correct += 1
                continue

            print(
                f"  {'WOULD' if args.dry_run else 'WILL'} update "
                f"{row['source_domain']!r}: "
                f"{row['destination_domain']!r} -> {composed!r}"
            )
            touched += 1
            if args.commit:
                conn.execute(
                    update_sql,
                    {
                        "id": row["id"],
                        "destination_domain": composed,
                        "source_postscript": source_postscript,
                    },
                )

    print()
    print(f"Examined:       {rows_examined}")
    print(f"To update:      {touched}")
    print(f"Already correct: {skipped_already_correct}")
    print(f"Misconfigured:  {skipped_no_credential_default}")
    if args.dry_run:
        print("\nDry run — no changes committed. Re-run with --commit to apply.")
    else:
        print("\nDone. Re-run to confirm idempotence (should report 0 to update).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
