"""Smoke test: GET /health returns the expected payload."""

from __future__ import annotations

from httpx import AsyncClient


async def test_health_returns_ok(client: AsyncClient) -> None:
    response = await client.get("/api/health")
    assert response.status_code == 200

    body = response.json()
    assert body["status"] == "ok"
    assert body["service"] == "netsapiens-migrator-api"
    assert body["version"] == "0.1.0"
    assert "env" in body
