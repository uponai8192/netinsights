"""Auth0 Management API client.

Sync only — invoked from one-shot CLIs (bootstrap-admin) and from request
handlers via run_in_executor / blocking call inside the signup flow. Reuses
settings.auth0_m2m_client_id / auth0_m2m_client_secret to obtain a Management
API token via client_credentials on every call (no caching in Phase 1.3).
"""

from __future__ import annotations

import httpx

from app.config import settings


class ManagementApiError(RuntimeError):
    """Surfaced when Auth0 Management API returns an error or unexpected shape."""


def _management_audience() -> str:
    return f"https://{settings.auth0_domain}/api/v2/"


def _api_base() -> str:
    return f"https://{settings.auth0_domain}/api/v2"


def get_management_token() -> str:
    if not settings.auth0_m2m_client_id or not settings.auth0_m2m_client_secret:
        raise ManagementApiError(
            "AUTH0_M2M_CLIENT_ID and AUTH0_M2M_CLIENT_SECRET must be set; "
            "create the M2M Application in Auth0 and copy the values into .env."
        )

    resp = httpx.post(
        f"https://{settings.auth0_domain}/oauth/token",
        json={
            "client_id": settings.auth0_m2m_client_id,
            "client_secret": settings.auth0_m2m_client_secret,
            "audience": _management_audience(),
            "grant_type": "client_credentials",
        },
        timeout=10.0,
    )
    if resp.status_code != 200:
        raise ManagementApiError(f"client_credentials grant failed: {resp.status_code} {resp.text}")
    payload = resp.json()
    token = payload.get("access_token")
    if not token:
        raise ManagementApiError("Auth0 token response missing access_token")
    return token


def _auth_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {get_management_token()}"}


def lookup_user_by_email(email: str) -> dict:
    resp = httpx.get(
        f"{_api_base()}/users-by-email",
        params={"email": email},
        headers=_auth_headers(),
        timeout=10.0,
    )
    if resp.status_code != 200:
        raise ManagementApiError(f"users-by-email failed: {resp.status_code} {resp.text}")
    matches = resp.json()
    if not isinstance(matches, list):
        raise ManagementApiError("users-by-email returned a non-array body")
    if len(matches) == 0:
        raise ManagementApiError(f"no Auth0 user found with email {email}")
    if len(matches) > 1:
        details = []
        for u in matches:
            user_id = u.get("user_id", "?")
            identities = u.get("identities") or []
            connections = ", ".join(str(idn.get("connection", "?")) for idn in identities) or "?"
            details.append(f"{user_id} (connections: {connections})")
        raise ManagementApiError(
            f"multiple Auth0 users found with email {email}: {'; '.join(details)}. "
            "Resolve in the Auth0 dashboard before re-running."
        )
    return matches[0]


def create_user(email: str, password: str, name: str) -> dict:
    """POST /api/v2/users on the default username/password connection.

    Returns the Auth0 user dict (must include ``user_id``). Raises
    ManagementApiError on conflict (409 user_already_exists) or any other
    non-201 response.
    """
    resp = httpx.post(
        f"{_api_base()}/users",
        json={
            "email": email,
            "password": password,
            "name": name,
            "connection": "Username-Password-Authentication",
            "email_verified": False,
        },
        headers=_auth_headers(),
        timeout=10.0,
    )
    if resp.status_code == 409:
        raise ManagementApiError(
            f"an Auth0 user with email {email} already exists; resolve in the dashboard"
        )
    if resp.status_code != 201:
        raise ManagementApiError(f"create_user failed: {resp.status_code} {resp.text}")
    body = resp.json()
    if not isinstance(body, dict) or not body.get("user_id"):
        raise ManagementApiError("create_user response missing user_id")
    return body


def set_user_app_metadata(user_id: str, metadata: dict) -> None:
    """PATCH /api/v2/users/{id} to set app_metadata. Replaces the listed keys."""
    resp = httpx.patch(
        f"{_api_base()}/users/{user_id}",
        json={"app_metadata": metadata},
        headers=_auth_headers(),
        timeout=10.0,
    )
    if resp.status_code != 200:
        raise ManagementApiError(f"set_user_app_metadata failed: {resp.status_code} {resp.text}")


def assign_role_to_user(user_id: str, role_name: str) -> None:
    """Look the role up by exact name match, then POST it to the user.

    Auth0's ?name_filter= is a contains-match, so we filter exact-equal client
    side. 0 or >1 exact matches is a configuration error.
    """
    headers = _auth_headers()  # one token reused across both calls
    list_resp = httpx.get(
        f"{_api_base()}/roles",
        params={"name_filter": role_name},
        headers=headers,
        timeout=10.0,
    )
    if list_resp.status_code != 200:
        raise ManagementApiError(f"list roles failed: {list_resp.status_code} {list_resp.text}")
    roles = list_resp.json()
    if not isinstance(roles, list):
        raise ManagementApiError("list roles returned a non-array body")
    exact = [r for r in roles if isinstance(r, dict) and r.get("name") == role_name]
    if len(exact) == 0:
        raise ManagementApiError(f"no Auth0 role named '{role_name}'; create it in the dashboard")
    if len(exact) > 1:
        raise ManagementApiError(
            f"multiple Auth0 roles named '{role_name}'; resolve in the dashboard"
        )
    role_id = exact[0].get("id")
    if not role_id:
        raise ManagementApiError(f"role '{role_name}' has no id")

    assign_resp = httpx.post(
        f"{_api_base()}/users/{user_id}/roles",
        json={"roles": [role_id]},
        headers=headers,
        timeout=10.0,
    )
    if assign_resp.status_code != 204:
        raise ManagementApiError(
            f"assign_role_to_user failed: {assign_resp.status_code} {assign_resp.text}"
        )


def delete_user(user_id: str) -> None:
    """DELETE /api/v2/users/{id}. Used by the signup rollback path."""
    resp = httpx.delete(
        f"{_api_base()}/users/{user_id}",
        headers=_auth_headers(),
        timeout=10.0,
    )
    if resp.status_code != 204:
        raise ManagementApiError(f"delete_user failed: {resp.status_code} {resp.text}")
