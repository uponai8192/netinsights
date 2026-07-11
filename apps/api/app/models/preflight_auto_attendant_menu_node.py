"""PreflightAutoAttendantMenuNode — one captured AA menu-tree node.

Phase 2-iii.5 captures the recursive menu tree of an auto-attendant.
Each row is one node in the tree; the parent_auto_attendant_menu_node_id
self-FK + parent_option_key columns express tree linkage (per Section
1 D7's tree-reconstruction contract).

Tree-walk algorithm in app/services/preflight._fetch_auto_attendant_tree
populates id at Python construction time so child nodes can reference
parent.id before session.add_all() runs. This requires Python-side
default=uuid4 on the id column (IdMixin's server_default-only
gen_random_uuid() does NOT populate id until INSERT — too late for
the recursion). This class therefore OVERRIDES IdMixin's id column.

Soft FKs (source_user_ext for user references, prompt_id for cross-AA
references) match Phase 2-iii / 2-iv precedent. Service-layer alignment
warnings (Section 1 D9) surface drift; DB doesn't enforce.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import IdMixin, TenantMixin, TimestampMixin


class PreflightAutoAttendantMenuNode(IdMixin, TimestampMixin, TenantMixin, Base):
    __tablename__ = "preflight_auto_attendant_menu_node"

    # Override IdMixin's id column so node.id is populated at Python
    # construction time. Section 1 D2's recursion algorithm needs
    # node.id BEFORE session.add_all() runs (to reference as
    # parent_node_id in child _walk calls). SQLAlchemy 2.0's
    # ``default=callable`` fires at flush (INSERT), NOT at __init__,
    # so the ``__init__`` override below explicitly assigns
    # ``uuid4()`` when an id is not passed. ``server_default`` is the
    # cross-language safety net for non-ORM INSERTs.
    id: Mapped[UUID] = mapped_column(  # type: ignore[assignment]
        PgUUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )

    def __init__(self, **kwargs: Any) -> None:
        # Populate id at construction time per the R2-M1 / HIGH #2
        # contract — child _walk calls reference parent.id before
        # any flush. SQLAlchemy 2.0 ``default=callable`` does not
        # fire at __init__; this override does the equivalent work.
        kwargs.setdefault("id", uuid4())
        super().__init__(**kwargs)

    # TenantMixin override: CASCADE matches Phase 2-iv.2
    # PreflightAddressReference precedent and overrides the mixin's
    # default RESTRICT.
    tenant_id: Mapped[UUID] = mapped_column(  # type: ignore[assignment]
        PgUUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    # Capture context (parent run, domain, AA discovery row)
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
    preflight_auto_attendant_id: Mapped[UUID] = mapped_column(
        PgUUID(as_uuid=True),
        ForeignKey("preflight_auto_attendant.id", ondelete="CASCADE"),
        nullable=False,
    )

    # Tree linkage (HIGH #2 — full reconstruction without raw_response parsing)
    parent_auto_attendant_menu_node_id: Mapped[UUID | None] = mapped_column(
        PgUUID(as_uuid=True),
        ForeignKey(
            "preflight_auto_attendant_menu_node.id",
            ondelete="CASCADE",
        ),
        nullable=True,
    )
    parent_option_key: Mapped[str | None] = mapped_column(String, nullable=True)

    # Identity (Section 1 D7 + spec §6.11 (user, dial-plan, prompt))
    source_user_ext: Mapped[str] = mapped_column(String, nullable=False)
    prompt_id: Mapped[str] = mapped_column(String, nullable=False)
    time_frame: Mapped[str | None] = mapped_column(String, nullable=True)

    # Denormalized for query convenience per R2-L8 (find root/leaf
    # nodes without recursive CTE). Maintained at insert time by
    # passing depth as a parameter to _walk.
    depth: Mapped[int] = mapped_column(Integer, nullable=False)

    # Behavior flags (typed VARCHAR per MEDIUM #7 / R2-L5)
    flag_3digit_dial: Mapped[str | None] = mapped_column(String, nullable=True)
    flag_4digit_dial: Mapped[str | None] = mapped_column(String, nullable=True)
    flag_5digit_dial: Mapped[str | None] = mapped_column(String, nullable=True)
    flag_no_key_press: Mapped[str | None] = mapped_column(String, nullable=True)
    flag_unassigned_key_press: Mapped[str | None] = mapped_column(String, nullable=True)

    # Audio block — typed columns per Section 1 D7
    audio_filename: Mapped[str | None] = mapped_column(String, nullable=True)
    # NUMERIC not INTEGER per R2-L5 — float values not ruled out cross-domain.
    audio_duration_seconds: Mapped[float | None] = mapped_column(Numeric, nullable=True)
    # VARCHAR preserves raw "256.14 KB" encoding per R2-L4.
    audio_size_kilobytes: Mapped[str | None] = mapped_column(String, nullable=True)
    audio_created_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # TEXT (not VARCHAR) — URL with query-string tokens can grow long.
    audio_file_access_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    audio_script_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    audio_source: Mapped[str | None] = mapped_column(String, nullable=True)
    tts_voice_id: Mapped[str | None] = mapped_column(String, nullable=True)
    tts_language: Mapped[str | None] = mapped_column(String, nullable=True)

    # Options sparse map; key-filtered to ^option-[0-9]+$ at Pydantic
    # layer per D4. JSONB allows per-option metadata (description,
    # dest-app, dest-user) without declaring 12 nullable typed columns.
    options: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'{}'::jsonb"),
        default=dict,
    )

    # Discipline 11: full un-lifted Q2 response for audit.
    raw_response: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)

    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    __table_args__ = (
        UniqueConstraint(
            "preflight_run_id",
            "source_user_ext",
            "prompt_id",
            # SQLAlchemy naming convention auto-prepends
            # uq_preflight_auto_attendant_menu_node_. Final DB name:
            # uq_preflight_auto_attendant_menu_node_run_user_prompt.
            name="run_user_prompt",
        ),
        # Tree-traversal queries: find children of a node.
        Index(
            "ix_preflight_auto_attendant_menu_node_parent",
            "parent_auto_attendant_menu_node_id",
        ),
        # Per-run + per-AA queries.
        Index(
            "ix_preflight_auto_attendant_menu_node_run",
            "preflight_run_id",
        ),
        Index(
            "ix_preflight_auto_attendant_menu_node_aa",
            "preflight_auto_attendant_id",
        ),
        # tenant_id index already provided by TenantMixin (index=True
        # on the mixin's column declaration); no separate Index needed.
    )
