"""Database layer: declarative base, mixins, async session, tenant scoping."""

from app.db.base import Base, metadata
from app.db.mixins import IdMixin, SoftDeleteMixin, TenantMixin, TimestampMixin
from app.db.session import async_session_factory, engine, get_session
from app.db.tenant_context import (
    TenantContextMissingError,
    current_tenant_id_var,
    reset_tenant,
    set_tenant,
)

__all__ = [
    "Base",
    "IdMixin",
    "SoftDeleteMixin",
    "TenantContextMissingError",
    "TenantMixin",
    "TimestampMixin",
    "async_session_factory",
    "current_tenant_id_var",
    "engine",
    "get_session",
    "metadata",
    "reset_tenant",
    "set_tenant",
]
