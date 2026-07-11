"""Liveness probe. Public, unauthenticated. See ARCHITECTURE.md § 4.7."""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from app.config import settings

router = APIRouter(prefix="/api", tags=["health"])


class HealthResponse(BaseModel):
    status: str
    service: str
    version: str
    env: str


@router.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    return HealthResponse(
        status="ok",
        service="netsapiens-migrator-api",
        version=settings.version,
        env=settings.app_env,
    )
