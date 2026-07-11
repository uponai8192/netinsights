"""SQLAlchemy event listeners for tenant scoping.

Registered at import time. Importing `app.db.session` triggers this module's
import (see session.py), which is the entrypoint for the FastAPI app and tests.
"""

from __future__ import annotations

import logging
from uuid import UUID

from sqlalchemy import event
from sqlalchemy.orm import ORMExecuteState, Session, with_loader_criteria

from app.config import settings
from app.db.mixins import TenantMixin
from app.db.tenant_context import (
    TenantContextMissingError,
    current_tenant_id_var,
)

log = logging.getLogger(__name__)

UNREACHABLE_UUID = UUID("00000000-0000-0000-0000-000000000000")

_SCOPED_ENVS = {"development", "test", "testing", "production", "staging"}


def _is_strict_env() -> bool:
    return settings.app_env in {"development", "test", "testing"}


def _query_touches_tenant_table(orm_execute_state: ORMExecuteState) -> bool:
    return any(issubclass(mapper.class_, TenantMixin) for mapper in orm_execute_state.all_mappers)


@event.listens_for(Session, "do_orm_execute")
def _scope_tenant(orm_execute_state: ORMExecuteState) -> None:
    """Inject a tenant_id filter on every ORM SELECT that targets a
    TenantMixin model.

    - Reads current_tenant_id_var.
    - Unset + dev/test => raise TenantContextMissingError.
    - Unset + prod/staging => log warning, filter by an unreachable UUID
      (returns empty rather than leaking another tenant's rows).

    Bulk INSERT / UPDATE / DELETE statements are skipped: tenant_id is supplied
    by the caller on inserts, and explicit WHERE clauses are required on
    updates/deletes by convention. Scoping enforcement applies to SELECT only.
    Queries against models without TenantMixin (e.g. Invitation) pass through
    untouched.
    """
    if not orm_execute_state.is_select:
        return
    if not _query_touches_tenant_table(orm_execute_state):
        return
    # Opt-out: queries that fundamentally pre-date tenant context (the auth
    # lookup by globally-unique external_id, the bootstrap script's user
    # check) pass .execution_options(skip_tenant_scoping=True). Every call
    # site is a potential cross-tenant data leak — review carefully.
    if orm_execute_state.execution_options.get("skip_tenant_scoping"):
        return

    tid = current_tenant_id_var.get()
    if tid is None:
        if _is_strict_env():
            raise TenantContextMissingError(
                "Tenant-scoped query executed with no tenant context. "
                "Set app.db.tenant_context.current_tenant_id_var before querying "
                "tenant-scoped tables."
            )
        log.warning(
            "tenant_context_missing_in_prod: filtering by unreachable UUID; "
            "this likely indicates a bug in the auth middleware."
        )
        tid = UNREACHABLE_UUID

    orm_execute_state.statement = orm_execute_state.statement.options(
        with_loader_criteria(
            TenantMixin,
            lambda cls: cls.tenant_id == tid,
            include_aliases=True,
        )
    )
