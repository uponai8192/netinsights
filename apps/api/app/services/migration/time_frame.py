"""Phase 3-MVP time-frame writer per Section 1 §1.2.3.

WRITE_ORDER position 3. Creates the domain's time-frame definitions.

Two captured shapes (Phase 2-ii.5 discriminated union): ``always``
(no schedule data) and ``days-of-week`` (per-day begin/end windows in
``preflight_time_frame_days_of_week``). The days-of-week schedule
object is rebuilt from the captured structured columns.

Idempotency (D4): time-frame ids are destination-assigned, so
read-first is a list-and-match on ``timeframe-name``.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.engine.netsapiens.client import NetSapiensClient
from app.engine.netsapiens.paths import time_frames_path
from app.models.preflight_time_frame import PreflightTimeFrame
from app.models.preflight_time_frame_days_of_week import PreflightTimeFrameDaysOfWeek
from app.services.migration._helpers import extract_list, record_mapping

_DOW_DAYS = ("sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday")
_DOW_SLOTS = ("begin_time_1", "end_time_1", "begin_time_2", "end_time_2")
_DOW_RECURRENCE = (
    "timeframe_recurrence_begin_date",
    "timeframe_recurrence_type",
    "timeframe_recurrence_custom_interval_count",
    "timeframe_recurrence_custom_interval",
    "timeframe_recurrence_custom_interval_option",
    "timeframe_recurrence_end_option",
    "timeframe_recurrence_end_date",
    "timeframe_expiry_datetime",
    "timeframe_next_observance_datetime",
)


def _dow_to_payload(dow: PreflightTimeFrameDaysOfWeek) -> dict:
    """Rebuild one ``timeframe-days-of-week-array`` entry from the
    captured structured columns (column name → kebab API field)."""
    out: dict[str, object] = {}
    for day in _DOW_DAYS:
        for slot in _DOW_SLOTS:
            col = f"timeframe_weekly_{day}_{slot}"
            out[col.replace("_", "-")] = getattr(dow, col) or ""
    for col in _DOW_RECURRENCE:
        val = getattr(dow, col)
        out[col.replace("_", "-")] = "" if val is None else val
    return out


async def write_time_frame(
    *,
    session: AsyncSession,
    migration_run_id: UUID,
    tenant_id: UUID,
    dest_domain: str,
    time_frame: PreflightTimeFrame,
    dow_entries: list[PreflightTimeFrameDaysOfWeek],
    destination_client: NetSapiensClient,
) -> tuple[str, str]:
    """Create (or skip) one destination time frame. Returns ``(name, action)``."""
    path = time_frames_path(dest_domain)
    name = time_frame.timeframe_name

    body = await destination_client._request_json("GET", path)
    for item in extract_list(body, "timeframes"):
        if item.get("timeframe-name") == name:
            await record_mapping(
                session,
                tenant_id=tenant_id,
                migration_run_id=migration_run_id,
                source_entity_type="time_frame",
                source_entity_id=name,
                destination_entity_id=name,
                idempotency_action="skipped_exists",
            )
            return name, "skipped_exists"

    # timeframe-type is required on every create (empirically — a
    # payload without it 400s "Missing parameter").
    payload: dict[str, object] = {
        "synchronous": "yes",
        "timeframe-name": name,
        "timeframe-type": time_frame.timeframe_type or "always",
    }
    if time_frame.timeframe_type == "days-of-week":
        payload["timeframe-days-of-week-array"] = [_dow_to_payload(d) for d in dow_entries]

    await destination_client._request_json("POST", path, json_body=payload)
    await record_mapping(
        session,
        tenant_id=tenant_id,
        migration_run_id=migration_run_id,
        source_entity_type="time_frame",
        source_entity_id=name,
        destination_entity_id=name,
        idempotency_action="created",
    )
    return name, "created"
