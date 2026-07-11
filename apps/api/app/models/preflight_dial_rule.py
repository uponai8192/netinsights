"""PreflightDialRule model — captured dial-plan rule.

NetSapiens stores dial rules under ``/domains/{d}/dialplans/{d}/dialrules``
(the domain name appears twice in the path — the second occurrence is the
dial-plan name; for in-domain dial plans this matches the domain).

The unique constraint on (preflight_run_id, source_dialrule_id) means a
re-capture inside the same run is a programming error, not a normal case.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Integer, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import IdMixin, TenantMixin, TimestampMixin


class PreflightDialRule(IdMixin, TimestampMixin, TenantMixin, Base):
    __tablename__ = "preflight_dial_rule"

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

    source_domain: Mapped[str] = mapped_column(String, nullable=False)
    source_dialrule_id: Mapped[str] = mapped_column(String, nullable=False)

    dial_plan: Mapped[str | None] = mapped_column(String, nullable=True)
    dial_rule_description: Mapped[str | None] = mapped_column(String, nullable=True)
    dial_rule_matching_from_user: Mapped[str | None] = mapped_column(String, nullable=True)
    dial_rule_matching_request_user: Mapped[str | None] = mapped_column(String, nullable=True)
    dial_rule_matching_to_user: Mapped[str | None] = mapped_column(String, nullable=True)
    dial_rule_matching_to_host: Mapped[str | None] = mapped_column(String, nullable=True)
    dial_rule_matching_to_uri: Mapped[str | None] = mapped_column(String, nullable=True)
    dial_rule_application: Mapped[str | None] = mapped_column(String, nullable=True)
    dial_rule_parameter: Mapped[str | None] = mapped_column(String, nullable=True)
    dial_rule_translation_destination_user: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    dial_rule_translation_destination_host: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    dial_rule_translation_source_name: Mapped[str | None] = mapped_column(String, nullable=True)
    dial_rule_translation_source_user: Mapped[str | None] = mapped_column(String, nullable=True)
    dial_rule_translation_source_host: Mapped[str | None] = mapped_column(String, nullable=True)
    dial_rule_responder: Mapped[str | None] = mapped_column(String, nullable=True)
    priority: Mapped[int | None] = mapped_column(Integer, nullable=True)
    time_frame: Mapped[str | None] = mapped_column(String, nullable=True)
    enable: Mapped[str | None] = mapped_column(String, nullable=True)

    raw_response: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    __table_args__ = (
        UniqueConstraint(
            "preflight_run_id",
            "source_dialrule_id",
            name="uq_preflight_dial_rule_run_dialrule",
        ),
    )
