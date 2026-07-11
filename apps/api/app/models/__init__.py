"""SQLAlchemy ORM models. Importing this module registers every model on the
shared metadata, which is what Alembic's env.py and metadata.create_all rely on.
"""

from app.models.audit_log import AuditLog
from app.models.domain_mapping import DomainMapping
from app.models.invitation import Invitation
from app.models.migration_id_mapping import MigrationIdMapping
from app.models.migration_run import MigrationRun
from app.models.platform_credential import PlatformCredential
from app.models.preflight_address import PreflightAddress
from app.models.preflight_address_reference import PreflightAddressReference
from app.models.preflight_auto_attendant import PreflightAutoAttendant
from app.models.preflight_auto_attendant_menu_node import PreflightAutoAttendantMenuNode
from app.models.preflight_call_queue import PreflightCallQueue
from app.models.preflight_call_queue_agent import PreflightCallQueueAgent
from app.models.preflight_dial_rule import PreflightDialRule
from app.models.preflight_domain import PreflightDomain
from app.models.preflight_phone import PreflightPhone
from app.models.preflight_phone_number import PreflightPhoneNumber
from app.models.preflight_run import PreflightRun
from app.models.preflight_time_frame import PreflightTimeFrame
from app.models.preflight_time_frame_days_of_week import PreflightTimeFrameDaysOfWeek
from app.models.preflight_user import PreflightUser
from app.models.preflight_user_answer_rule import PreflightUserAnswerRule
from app.models.preflight_user_device import PreflightUserDevice
from app.models.tenant import Tenant
from app.models.user import User

__all__ = [
    "AuditLog",
    "DomainMapping",
    "Invitation",
    "MigrationIdMapping",
    "MigrationRun",
    "PlatformCredential",
    "PreflightAddress",
    "PreflightAddressReference",
    "PreflightAutoAttendant",
    "PreflightAutoAttendantMenuNode",
    "PreflightCallQueue",
    "PreflightCallQueueAgent",
    "PreflightDialRule",
    "PreflightDomain",
    "PreflightPhone",
    "PreflightPhoneNumber",
    "PreflightRun",
    "PreflightTimeFrame",
    "PreflightTimeFrameDaysOfWeek",
    "PreflightUser",
    "PreflightUserAnswerRule",
    "PreflightUserDevice",
    "Tenant",
    "User",
]
