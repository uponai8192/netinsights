"""PreflightAddressReference model — derived scope reference per
captured preflight_address.

Phase 2-iv.2 separates address payload (preflight_address) from
scope reference (this table). One preflight_address can have N
reference rows: e.g., the same E911 address shared by a user and
two of their devices yields 3 reference rows (one user-scope, two
device-scope).

The compound CHECK constraint enforces the D4 1:1 mapping between
reference_scope, referencing_entity_type, AND the per-scope
nullability contract on source_user_ext / source_device_id (full
row-shape contract, not just scope-to-type mapping).

The NULLS NOT DISTINCT unique index prevents duplicate references
within a run for the same (scope, user_ext, device_id) tuple.
Uniqueness is per-run; cross-run duplicates are intentional (each
preflight run captures its own reference snapshot).

Soft-FK to preflight_user / preflight_user_device via source_user_ext
+ source_device_id (not enforced; matches Phase 2-iv precedent for
cross-entity soft references). Validation of soft-FK integrity lives
in service-layer tests, not in DB constraints.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    String,
)
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import IdMixin, TenantMixin, TimestampMixin


class PreflightAddressReference(IdMixin, TimestampMixin, TenantMixin, Base):
    __tablename__ = "preflight_address_reference"

    # TenantMixin override: CASCADE matches Phase 2-iv PreflightUserDevice
    # precedent and overrides the mixin's default RESTRICT. created_at +
    # updated_at come from TimestampMixin; this table's rows are
    # conceptually immutable post-derivation but the mixin's updated_at
    # is harmless and keeps consistency with sibling preflight_* tables.
    tenant_id: Mapped[UUID] = mapped_column(  # type: ignore[assignment]
        PgUUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    preflight_run_id: Mapped[UUID] = mapped_column(
        PgUUID(as_uuid=True),
        ForeignKey("preflight_runs.id", ondelete="CASCADE"),
        nullable=False,
    )
    preflight_domain_id: Mapped[UUID] = mapped_column(
        PgUUID(as_uuid=True),
        ForeignKey("preflight_domain.id", ondelete="CASCADE"),
        nullable=False,
    )
    preflight_address_id: Mapped[UUID] = mapped_column(
        PgUUID(as_uuid=True),
        ForeignKey("preflight_address.id", ondelete="CASCADE"),
        nullable=False,
    )

    # Identity
    source_emergency_address_id: Mapped[str] = mapped_column(String, nullable=False)

    # Classification (full row-shape contract enforced by compound CHECK)
    reference_scope: Mapped[str] = mapped_column(String, nullable=False)
    referencing_entity_type: Mapped[str] = mapped_column(String, nullable=False)

    # Soft references to referencing entity
    source_user_ext: Mapped[str | None] = mapped_column(String, nullable=True)
    source_device_id: Mapped[str | None] = mapped_column(String, nullable=True)

    __table_args__ = (
        CheckConstraint(
            # Empty-string source_user_ext / source_device_id values pass
            # the IS NOT NULL clauses below. Accepted: matches Phase 2-iv
            # PreflightUserDevice precedent on source_user_ext (no
            # empty-string defense). Service-layer derivation guards by
            # construction since it copies from preflight_user.source_user_ext
            # / preflight_user_device.device which are themselves NOT NULL.
            "(reference_scope = 'domain' "
            " AND referencing_entity_type = 'domain' "
            " AND source_user_ext IS NULL "
            " AND source_device_id IS NULL) "
            "OR (reference_scope = 'user' "
            " AND referencing_entity_type = 'user' "
            " AND source_user_ext IS NOT NULL "
            " AND source_device_id IS NULL) "
            "OR (reference_scope = 'device' "
            " AND referencing_entity_type = 'user_device' "
            " AND source_user_ext IS NOT NULL "
            " AND source_device_id IS NOT NULL) "
            "OR (reference_scope = 'caller_id' "
            " AND referencing_entity_type = 'caller_id_endpoint' "
            " AND source_user_ext IS NULL "
            " AND source_device_id IS NULL) "
            "OR (reference_scope = 'orphan' "
            " AND referencing_entity_type = 'none' "
            " AND source_user_ext IS NULL "
            " AND source_device_id IS NULL)",
            # constraint_name only — SQLAlchemy's naming convention
            # ("ck": "ck_%(table_name)s_%(constraint_name)s") auto-prepends
            # ck_preflight_address_reference_. Final DB name:
            # ck_preflight_address_reference_row_shape_check.
            name="row_shape_check",
        ),
        Index(
            "uq_preflight_address_reference_run_id_scope_user_device",
            "preflight_run_id",
            "source_emergency_address_id",
            "reference_scope",
            "source_user_ext",
            "source_device_id",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
        Index(
            "ix_preflight_address_reference_run_source_id",
            "preflight_run_id",
            "source_emergency_address_id",
        ),
        Index(
            "ix_preflight_address_reference_scope",
            "preflight_run_id",
            "reference_scope",
        ),
        Index(
            "ix_preflight_address_reference_address",
            "preflight_address_id",
        ),
    )
