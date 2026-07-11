"""Phase 3-MVP Step 6 — tests for the call_queue + queue_agent writers.

Covers the call_queue create path and the ``patched_exists`` config
path (the existing-queue case is no longer a bare skip — it PUTs the
source config and verifies persistence). Source ORM rows are
constructed transient (never flushed) — the writers read their
attributes directly and only ``record_mapping`` touches the DB.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from app.engine.netsapiens.errors import NetSapiensNotFound
from app.models.preflight_call_queue import PreflightCallQueue
from app.models.preflight_call_queue_agent import PreflightCallQueueAgent
from app.services.migration._helpers import get_destination_id
from app.services.migration.call_queue import write_call_queue
from app.services.migration.queue_agent import write_queue_agent
from tests.test_migration_helpers import _seed_run

_DEST = "abcrefrigeration.com.myvoip"


class _FakeClient:
    """Fake NetSapiensClient. ``get_raises=True`` makes GET raise
    NetSapiensNotFound (the get-by-key 404 branch); otherwise GET
    returns an empty list. POST returns an empty JSON object."""

    def __init__(self, *, get_raises: bool = False) -> None:
        self._get_raises = get_raises
        self.calls: list[tuple[str, str]] = []

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        json_body: dict | None = None,
    ):
        self.calls.append((method, path))
        if method == "POST":
            return {}
        if self._get_raises:
            raise NetSapiensNotFound(f"GET {path} returned 404", status_code=404)
        return []


async def test_write_call_queue_creates(db_session):
    tid, run_id = await _seed_run(db_session, slug=f"s6q-{uuid4().hex[:6]}")
    queue = PreflightCallQueue(
        source_domain="abcrefrigeration.com",
        source_callqueue_ext="2001",
        description="Day",
        callqueue_dispatch_type="Ring All",
        callqueue_agent_dispatch_timeout_seconds=15,
        raw_response={},
    )
    client = _FakeClient(get_raises=True)
    dest_id, action = await write_call_queue(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        dest_domain=_DEST,
        call_queue=queue,
        destination_client=client,
    )
    assert action == "created"
    assert dest_id == "2001"
    assert [m for m, _ in client.calls] == ["GET", "POST"]
    assert await get_destination_id(db_session, run_id, "call_queue", "2001") == "2001"


async def test_write_queue_agent_creates(db_session):
    tid, run_id = await _seed_run(db_session, slug=f"s6a-{uuid4().hex[:6]}")
    agent = PreflightCallQueueAgent(
        source_domain="abcrefrigeration.com",
        source_callqueue_ext="2001",
        callqueue_agent_id="sip:221c@abcrefrigeration.com",
        login_username="221@abcrefrigeration.com",
        callqueue_agent_wrap_up_allowance_seconds=30,
        raw_response={},
    )
    client = _FakeClient()
    dest_id, action = await write_queue_agent(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        dest_domain=_DEST,
        queue_agent=agent,
        destination_client=client,
    )
    assert action == "created"
    assert dest_id == "2001:221"
    assert [m for m, _ in client.calls] == ["GET", "POST"]
    got = await get_destination_id(db_session, run_id, "queue_agent", "2001:221")
    assert got == f"221@{_DEST}"


class _FakeQueueClient:
    """Stateful fake — GET returns the queue detail, PUT mutates it
    (skipping ``ignore_fields`` to simulate a field the destination API
    will not persist). ``exists=False`` makes GET raise 404."""

    def __init__(
        self,
        *,
        exists: bool = True,
        current: dict | None = None,
        ignore_fields: set[str] | None = None,
    ) -> None:
        self.exists = exists
        self.state: dict = dict(current or {})
        self.ignore_fields = ignore_fields or set()
        self.calls: list[tuple[str, str]] = []

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        json_body: dict | None = None,
    ):
        self.calls.append((method, path))
        if method == "GET":
            if not self.exists:
                raise NetSapiensNotFound(f"GET {path} returned 404", status_code=404)
            return dict(self.state)
        if method == "PUT":
            for key, val in (json_body or {}).items():
                if key == "synchronous" or key in self.ignore_fields:
                    continue
                self.state[key] = val
            return {}
        return {}  # POST


def _source_queue() -> PreflightCallQueue:
    return PreflightCallQueue(
        source_domain="abcrefrigeration.com",
        source_callqueue_ext="2001",
        description="Day",
        callqueue_dispatch_type="Ring All",
        callqueue_calculate_statistics="yes",
        callqueue_agent_dispatch_timeout_seconds=15,
        callqueue_max_wait_timeout_minutes=5,
        callqueue_max_current_callers_to_accept_new_callers=10,
        callqueue_sim_ring_increment=1,
        recording_configuration="no",
        raw_response={},
    )


def _bare_dest() -> dict:
    """An auto-created destination queue carrying platform defaults —
    several fields drifted from the source."""
    return {
        "callqueue": "2001",
        "description": "Day",
        "callqueue-dispatch-type": "1stAvail",
        "callqueue-calculate-statistics": "",
        "callqueue-agent-dispatch-timeout-seconds": 20,
        "callqueue-max-wait-timeout-minutes": 0,
        "callqueue-max-current-callers-to-accept-new-callers": 0,
        "callqueue-sim-ring-increment": 0,
        "recording-configuration": "no",
    }


async def test_write_call_queue_patches_existing(db_session):
    tid, run_id = await _seed_run(db_session, slug=f"s6p-{uuid4().hex[:6]}")
    client = _FakeQueueClient(current=_bare_dest())
    dest_id, action = await write_call_queue(
        session=db_session,
        migration_run_id=run_id,
        tenant_id=tid,
        dest_domain=_DEST,
        call_queue=_source_queue(),
        destination_client=client,
    )
    assert action == "patched_exists"
    assert dest_id == "2001"
    # GET(exists) -> PUT -> GET(verify); no POST means no duplicate queue.
    assert [m for m, _ in client.calls] == ["GET", "PUT", "GET"]
    # Source config converged onto the auto-created destination queue.
    assert client.state["callqueue-dispatch-type"] == "Ring All"
    assert client.state["callqueue-agent-dispatch-timeout-seconds"] == 15
    assert client.state["callqueue-max-wait-timeout-minutes"] == 5
    assert client.state["callqueue-max-current-callers-to-accept-new-callers"] == 10
    assert client.state["callqueue-calculate-statistics"] == "yes"


async def test_write_call_queue_raises_when_field_does_not_persist(db_session):
    tid, run_id = await _seed_run(db_session, slug=f"s6u-{uuid4().hex[:6]}")
    # The destination API silently ignores calculate-statistics — the
    # re-read must catch it as an explicit manual-action, not a skip.
    client = _FakeQueueClient(
        current=_bare_dest(), ignore_fields={"callqueue-calculate-statistics"}
    )
    with pytest.raises(RuntimeError) as exc:
        await write_call_queue(
            session=db_session,
            migration_run_id=run_id,
            tenant_id=tid,
            dest_domain=_DEST,
            call_queue=_source_queue(),
            destination_client=client,
        )
    assert "callqueue-calculate-statistics" in str(exc.value)
    assert "MANUAL ACTION" in str(exc.value)


async def test_write_call_queue_idempotent_across_runs(db_session):
    tid1, run1 = await _seed_run(db_session, slug=f"s6i1-{uuid4().hex[:6]}")
    client = _FakeQueueClient(current=_bare_dest())  # destination state persists
    _, a1 = await write_call_queue(
        session=db_session,
        migration_run_id=run1,
        tenant_id=tid1,
        dest_domain=_DEST,
        call_queue=_source_queue(),
        destination_client=client,
    )
    state_after_run1 = dict(client.state)

    tid2, run2 = await _seed_run(db_session, slug=f"s6i2-{uuid4().hex[:6]}")
    _, a2 = await write_call_queue(
        session=db_session,
        migration_run_id=run2,
        tenant_id=tid2,
        dest_domain=_DEST,
        call_queue=_source_queue(),
        destination_client=client,
    )
    assert a1 == a2 == "patched_exists"
    # Second run converges to the same config and never POSTs a duplicate.
    assert client.state == state_after_run1
    assert "POST" not in [m for m, _ in client.calls]
