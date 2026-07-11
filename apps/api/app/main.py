"""FastAPI app factory for the NetSapiens Migration Tool API."""

from __future__ import annotations

import logging
import sys
from typing import Any

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.routers import (
    admin,
    credentials,
    domain_mappings,
    health,
    invitations,
    me,
    migrations,
    office_manager,
    preflight,
    signup,
    source_domains,
    tenant_settings,
)


def configure_logging(env: str, level: str) -> None:
    log_level = getattr(logging, level.upper(), logging.INFO)
    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=log_level)

    processors: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]
    if env == "development":
        processors.append(structlog.dev.ConsoleRenderer())
    else:
        processors.append(structlog.processors.JSONRenderer())

    structlog.configure(
        processors=processors,
        wrapper_class=structlog.make_filtering_bound_logger(log_level),
        cache_logger_on_first_use=True,
    )


def create_app() -> FastAPI:
    configure_logging(settings.app_env, settings.log_level)

    app = FastAPI(
        title="NetSapiens Migration Tool API",
        version=settings.version,
        docs_url="/docs",
        redoc_url=None,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(health.router)
    app.include_router(me.router)
    app.include_router(admin.router)
    app.include_router(invitations.router)
    app.include_router(signup.router)
    app.include_router(credentials.router)
    app.include_router(tenant_settings.router)
    app.include_router(domain_mappings.router)
    app.include_router(preflight.router)
    app.include_router(migrations.router)
    app.include_router(source_domains.router)
    app.include_router(office_manager.router)

    return app


app = create_app()
