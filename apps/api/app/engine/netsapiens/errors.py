"""Typed exception hierarchy for NetSapiens API errors.

Maps HTTP status codes from NetSapiens v2 responses to typed Python errors so
callers never see raw httpx exceptions. The original NetSapiens
`{code, message}` body is preserved on the exception for diagnosis and audit.
"""

from __future__ import annotations


class NetSapiensError(Exception):
    """Base class for all NetSapiens API errors.

    Carries the HTTP status code observed and (when present) the NetSapiens
    `code` and `message` body fields parsed from the error response.
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        netsapiens_message: str | None = None,
        netsapiens_code: int | None = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.netsapiens_message = netsapiens_message
        self.netsapiens_code = netsapiens_code


class NetSapiensAuthError(NetSapiensError):
    """401 or 403 from NetSapiens. Credentials invalid, expired, or insufficient."""


class NetSapiensNotFound(NetSapiensError):
    """404 from NetSapiens. Resource (domain, address, user) doesn't exist."""


class NetSapiensRateLimit(NetSapiensError):
    """429 from NetSapiens. Caller exceeded request quota."""


class NetSapiensServerError(NetSapiensError):
    """5xx from NetSapiens. Platform-side failure; retry may help."""


class NetSapiensTimeout(NetSapiensError):
    """Network-layer timeout (connect, read, write, or pool)."""


class NetSapiensInvalidResponse(NetSapiensError):
    """Response was 2xx but the body was malformed (not JSON, wrong shape).

    Signals that something between us and NetSapiens — a proxy, a parked
    domain holding page, an API version mismatch — returned a 2xx without
    the expected JSON envelope.
    """
