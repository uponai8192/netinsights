"""Endpoint-type taxonomy constants for Phase 2-iv device capture.

Pure data module with zero imports from the rest of ``app``. Read by the
service layer (``classify_device_endpoint`` and writeback profiles) and by
the SQLAlchemy ``preflight_user_device`` model's CHECK constraint.

Alembic migrations do NOT import from this module (Discipline 19: migration
files are historical snapshots and must define their own frozen constants
inline). When the values here change, you are adding a new migration —
never mutating the historical CHECK expression in an existing one.
"""

from __future__ import annotations

PHYSICAL_PHONE_ACTIVE = "physical_phone_active"
PHYSICAL_PHONE_INACTIVE = "physical_phone_inactive"
PHYSICAL_PHONE_GHOST = "physical_phone_ghost"
ACROBITS_SOFTPHONE = "acrobits_softphone"
NETSAPIENS_MOBILE_IOS = "netsapiens_mobile_ios"
NETSAPIENS_MOBILE_ANDROID = "netsapiens_mobile_android"
UNKNOWN_ENDPOINT = "unknown_endpoint"

ENDPOINT_TYPES: tuple[str, ...] = (
    PHYSICAL_PHONE_ACTIVE,
    PHYSICAL_PHONE_INACTIVE,
    PHYSICAL_PHONE_GHOST,
    ACROBITS_SOFTPHONE,
    NETSAPIENS_MOBILE_IOS,
    NETSAPIENS_MOBILE_ANDROID,
    UNKNOWN_ENDPOINT,
)

ENDPOINT_TYPES_CHECK_EXPR: str = (
    "classify_endpoint_type IN (" + ", ".join(f"'{v}'" for v in ENDPOINT_TYPES) + ")"
)

HARDWARE_VENDOR_ALLOWLIST: tuple[str, ...] = (
    "yealink",
    "polycom",
    "cisco",
    "grandstream",
    "snom",
    "audiocodes",
    "fanvil",
    "mitel",
    "panasonic",
    "sangoma",
    "algo",
    "obihai",
)
