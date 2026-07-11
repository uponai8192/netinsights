"""SQLAlchemy ORM models. Importing this module registers every model on the
shared metadata, which is what Alembic's env.py and metadata.create_all rely on.
"""

from app.models.audit_log import AuditLog
from app.models.invitation import Invitation
from app.models.platform_credential import PlatformCredential
from app.models.tenant import Tenant
from app.models.user import User

__all__ = [
    "AuditLog",
    "Invitation",
    "PlatformCredential",
    "Tenant",
    "User",
]
