"""Shared helpers for NetSapiens-related tests.

Two patterns extracted from test_netsapiens_probe.py + test_netsapiens_client.py
(rule-of-three: probe + client = 2 consumers, justifies extraction).

  - ``mock_handler_factory(handler)``: wraps a handler in a MockTransport so
    tests can inspect which URLs were called.
  - ``load_fixture(name)``: reads a JSON file from tests/fixtures/netsapiens/.
  - ``json_response(body, status=200)``: build an httpx.Response with the
    real content-type header NetSapiens sends, so MockTransport responses
    match production shape exactly.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "netsapiens"


def load_fixture(name: str) -> Any:
    """Load and parse a JSON fixture from tests/fixtures/netsapiens/."""
    return json.loads((FIXTURES_DIR / name).read_text())


def json_response(body: Any, status_code: int = 200) -> httpx.Response:
    """Build an httpx.Response mimicking real NetSapiens shape: JSON body +
    application/json content-type header. The client's body-shape validation
    rejects 2xx responses without that header, so tests have to match.
    """
    return httpx.Response(
        status_code,
        json=body,
        headers={"Content-Type": "application/json"},
    )


def error_response(
    status_code: int, *, code: int | None = None, message: str = ""
) -> httpx.Response:
    """Build an error response matching NetSapiens' ``{code, message}`` body shape."""
    body: dict[str, Any] = {}
    if code is not None:
        body["code"] = code
    if message:
        body["message"] = message
    return httpx.Response(
        status_code,
        json=body,
        headers={"Content-Type": "application/json"},
    )


def make_mock_transport(
    handler: Callable[[httpx.Request], httpx.Response],
) -> tuple[httpx.MockTransport, list[httpx.Request]]:
    """Build a MockTransport + a list-of-requests sink the test can inspect."""
    seen: list[httpx.Request] = []

    def wrapped(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return handler(req)

    return httpx.MockTransport(wrapped), seen
