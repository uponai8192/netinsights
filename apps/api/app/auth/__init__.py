"""Auth0 JWT validation, FastAPI dependencies, and role enforcement."""

from app.auth.dependencies import get_current_user, require_role, verify_jwt
from app.auth.jwt_validator import AuthClaims, JWTValidationError, validate_token

__all__ = [
    "AuthClaims",
    "JWTValidationError",
    "get_current_user",
    "require_role",
    "validate_token",
    "verify_jwt",
]
