"""Tests for the migration ContextVar-bound warning collector.

The orchestrator binds a list via install_warning_collector; writers
running downstream in the same async task chain emit into it via
emit_warning. Same list lands in migration_runs.report.warnings JSONB
so an operator can query MANUAL ACTIONs across all migrations.

Behaviors pinned here:
- emit_warning prints to stdout (preserves the live-visibility
  behavior the in-flight myvoip hotfix series established).
- emit_warning appends to the bound collector with the message text
  (no "WARNING: " prefix — prefix is print-only).
- Out-of-context emit (no collector installed) is a no-op for the
  collector but still prints — keeps writers callable from one-off
  scripts / tests without scaffolding.
- ContextVar isolation: a collector bound in one task is not visible
  in another.
"""

from __future__ import annotations

import asyncio

from app.services.migration._warnings import emit_warning, install_warning_collector


def test_emit_warning_appends_to_bound_collector_and_prints(capsys):
    collector: list[str] = []
    install_warning_collector(collector)
    emit_warning("device 202: model drift; MANUAL ACTION: reconcile")
    out = capsys.readouterr().out
    # Stdout carries the prefix; collector carries the raw message.
    assert "WARNING: device 202" in out
    assert "MANUAL ACTION" in out
    assert collector == ["device 202: model drift; MANUAL ACTION: reconcile"]


def test_emit_warning_without_collector_is_no_op_but_still_prints(capsys):
    # Fresh context — no install_warning_collector call.
    # Use asyncio.run to isolate the ContextVar from prior tests.
    async def _run() -> None:
        emit_warning("standalone call from a one-off script")

    asyncio.run(_run())
    out = capsys.readouterr().out
    assert "WARNING: standalone call from a one-off script" in out


def test_collector_is_isolated_across_async_tasks():
    """ContextVars propagate via await within a task but NOT across
    sibling tasks unless the parent installs the collector before
    spawning them. Pin the expected isolation."""

    async def _emit_in_isolated_task(msg: str) -> list[str]:
        local_collector: list[str] = []
        install_warning_collector(local_collector)
        emit_warning(msg)
        return local_collector

    async def _main() -> tuple[list[str], list[str]]:
        # Two sibling tasks each install their own collector — they
        # should not bleed into each other.
        a, b = await asyncio.gather(
            _emit_in_isolated_task("from task A"),
            _emit_in_isolated_task("from task B"),
        )
        return a, b

    a, b = asyncio.run(_main())
    assert a == ["from task A"]
    assert b == ["from task B"]


def test_propagate_preflight_manual_actions_filters_severity_and_formats():
    """_propagate_preflight_manual_actions pulls only severity=
    'manual_action' rows from preflight warnings, formats each as a
    flat string for the migration report. Info/warning severities
    stay on the preflight detail page where they belong.

    Live-surfaced on fontainmechanical.com.mv 2026-05-26: 3
    TIMEFRAME_SPECIFIC_DATES_NOT_FULLY_MIGRATED preflight warnings
    weren't reaching the migration report — operators only saw 4
    migration-side warnings, missing the timeframe follow-up."""
    from app.services.migration import _propagate_preflight_manual_actions

    preflight_warnings = [
        {
            "warning_code": "TIMEFRAME_SPECIFIC_DATES_NOT_FULLY_MIGRATED",
            "severity": "manual_action",
            "entity_type": "time_frame",
            "entity_id": "Holidays",
            "message": "specific-dates schedule needs manual portal config.",
            "raw_response": None,
        },
        {
            "warning_code": "UNKNOWN_ENDPOINT_USER_AGENT",
            "severity": "warning",
            "entity_type": "device",
            "entity_id": "101wp",
            "message": "Unrecognized device-sip-registration-user-agent",
            "raw_response": None,
        },
        {
            "warning_code": "DUPLICATE_ADDRESS_RECORDED",
            "severity": "info",
            "entity_type": "address",
            "entity_id": "a-123",
            "message": "duplicate source row collapsed",
            "raw_response": None,
        },
        {
            "warning_code": "TIMEFRAME_SPECIFIC_DATES_NOT_FULLY_MIGRATED",
            "severity": "manual_action",
            "entity_type": "time_frame",
            "entity_id": "Early Close",
            "message": "specific-dates schedule needs manual portal config.",
            "raw_response": None,
        },
    ]

    propagated = _propagate_preflight_manual_actions(preflight_warnings)
    # Only the 2 manual_action rows; info + warning severities skipped.
    assert len(propagated) == 2
    # Format: "[from preflight] CODE (entity_type entity_id): message"
    assert all(s.startswith("[from preflight] ") for s in propagated)
    assert any("Holidays" in s for s in propagated)
    assert any("Early Close" in s for s in propagated)
    # The warning/info severity rows did NOT propagate.
    assert all("UNKNOWN_ENDPOINT_USER_AGENT" not in s for s in propagated)
    assert all("DUPLICATE_ADDRESS_RECORDED" not in s for s in propagated)


def test_propagate_preflight_manual_actions_handles_none_and_empty():
    """Empty or None inputs are no-ops — no preflight warnings means
    nothing to propagate, never an exception."""
    from app.services.migration import _propagate_preflight_manual_actions

    assert _propagate_preflight_manual_actions(None) == []
    assert _propagate_preflight_manual_actions([]) == []


def test_emit_warning_propagates_through_await():
    """A writer's emit inside a deeply nested await chain still lands
    in the orchestrator's collector. This is the actual contract the
    migration writers rely on."""

    async def _deep_writer() -> None:
        await asyncio.sleep(0)
        emit_warning("nested writer warning")

    async def _orchestrator() -> list[str]:
        collector: list[str] = []
        install_warning_collector(collector)
        await _deep_writer()
        return collector

    result = asyncio.run(_orchestrator())
    assert result == ["nested writer warning"]
