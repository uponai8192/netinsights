"""Per-run warning collector for the migration orchestrator.

Writers emit MANUAL ACTION warnings via :func:`emit_warning`. The
orchestrator binds a collector list at run start via
:func:`install_warning_collector` — subsequent emits in writers running
inside that async task chain land in the bound list. The same list
gets merged into ``migration_runs.report.warnings`` (JSONB), so an
operator can query "which manual actions are pending" across all
migrations.

Why a ContextVar (not a parameter)? Writers were originally designed
without a warning channel, so the in-flight 2026-05-25 myvoip hotfix
series (4d69bea / ec93ac3 / 9207713 / a64be1a / 7020586) used bare
``print()`` calls. Adding a ``warnings:`` parameter to every writer
would touch ~8 signatures + their tests; ContextVars give us the
collector for free along the async-task chain with one module to
import. The downside (implicit dependency) is contained: only the
orchestrator binds, only writers emit.

:func:`emit_warning` also ``print()``s the line for live visibility —
matches the behavior the operator expects when watching a migration
in their terminal. Out-of-context calls (one-off scripts, tests
without scaffolding) still get the print; the collector append is a
no-op when no collector is installed.
"""

from __future__ import annotations

from contextvars import ContextVar

_warnings_var: ContextVar[list[str] | None] = ContextVar("migration_warnings", default=None)


def install_warning_collector(collector: list[str]) -> None:
    """Bind a collector list to the current async context. The
    orchestrator calls this once per run; writers running inside the
    run's task chain emit into it via :func:`emit_warning`.

    Pass the same ``extra_warnings`` list the orchestrator uses for
    pre-walk warnings — keeps a single source of truth for the report.
    """
    _warnings_var.set(collector)


def emit_warning(message: str) -> None:
    """Surface a MANUAL ACTION warning to both stdout and the run's
    report-warnings list (if a collector is bound).

    Convention: ``message`` is the operator-visible sentence WITHOUT
    the ``"WARNING: "`` prefix or leading whitespace — the helper
    adds the prefix consistently. Example::

        emit_warning(
            f"device {ext}: source config did not persist via PUT — "
            f"{drift}. MANUAL ACTION: ..."
        )
    """
    print(f"  WARNING: {message}", flush=True)
    collector = _warnings_var.get()
    if collector is not None:
        collector.append(message)
