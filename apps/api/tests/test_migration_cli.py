"""Phase 3-MVP Step 8 — CLI smoke test for scripts/migrate_domain.py.

A pure subprocess test — no DB, no live HTTP. Confirms the CLI module
imports cleanly and its argparse surface exposes the D9 flags. Deep
CLI behavior is covered by the live end-to-end run, not unit tests.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

_API_DIR = Path(__file__).resolve().parent.parent


def test_migrate_domain_cli_help():
    result = subprocess.run(
        [sys.executable, "scripts/migrate_domain.py", "--help"],
        cwd=_API_DIR,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "--tenant-id" in result.stdout
    assert "--preflight-run-id" in result.stdout
    assert "--dry-run" in result.stdout
