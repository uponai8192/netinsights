"""Auth0 JWT validation: JWKS fetch + signature/iss/aud/exp checks.

The JWKS client is module-scoped so the public key cache survives across requests.
Tests monkeypatch JWKS_CLIENT.get_signing_key_from_jwt to avoid hitting Auth0.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import jwt
from jwt import PyJWKClient

from app.config import settings


class JWTValidationError(Exception):
    """Raised when a token fails any validation step. Mapped to 401 by the dep."""


@dataclass(frozen=True)
class AuthClaims:
    sub: str
    email: str | None
    name: str | None
    roles: tuple[str, ...]
    tenant_id_str: str | None


# Bumping lifespan from PyJWT's default of 5 minutes — Auth0 rotates JWKS rarely;
# 60 minutes balances staleness against rate limits on the JWKS endpoint.
JWKS_CLIENT: PyJWKClient = PyJWKClient(
    settings.auth0_jwks_url,
    cache_keys=True,
    lifespan=3600,
)


def validate_token(token: str) -> AuthClaims:
    try:
        signing_key = JWKS_CLIENT.get_signing_key_from_jwt(token)
    except Exception as e:
        raise JWTValidationError("could not resolve signing key") from e

    try:
        decoded: dict[str, Any] = jwt.decode(
            token,
            key=signing_key.key,
            algorithms=["RS256"],
            audience=settings.auth0_audience,
            issuer=settings.auth0_issuer,
            options={"require": ["exp", "iss", "aud", "sub"]},
        )
    except jwt.ExpiredSignatureError as e:
        raise JWTValidationError("token expired") from e
    except jwt.InvalidAudienceError as e:
        raise JWTValidationError("invalid audience") from e
    except jwt.InvalidIssuerError as e:
        raise JWTValidationError("invalid issuer") from e
    except jwt.InvalidSignatureError as e:
        raise JWTValidationError("invalid signature") from e
    except jwt.MissingRequiredClaimError as e:
        raise JWTValidationError(f"missing required claim: {e.claim}") from e
    except jwt.InvalidTokenError as e:
        raise JWTValidationError("invalid token") from e

    ns = settings.auth0_namespace
    raw_roles = decoded.get(f"{ns}/roles", [])
    roles: tuple[str, ...] = (
        tuple(r for r in raw_roles if isinstance(r, str)) if isinstance(raw_roles, list) else ()
    )
    tenant_id_str = decoded.get(f"{ns}/tenant_id")
    if tenant_id_str is not None and not isinstance(tenant_id_str, str):
        tenant_id_str = None

    return AuthClaims(
        sub=decoded["sub"],
        email=decoded.get("email"),
        name=decoded.get("name"),
        roles=roles,
        tenant_id_str=tenant_id_str,
    )
