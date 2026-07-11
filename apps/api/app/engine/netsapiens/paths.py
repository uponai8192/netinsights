"""Centralized NetSapiens v2 URL path constants.

Probed against Viirtue (claude.com.mv test domain) — see Phase 2-i recon notes.
Kept centralized so endpoint URL changes (e.g., the still-unknown device path)
don't require touching client code.
"""

from __future__ import annotations

from urllib.parse import quote

NS_API_BASE = "/ns-api/v2"
# NetSapiens v2 token-issuance endpoint. Discovered live (Phase 2-iv.2
# Steps 10-11 setup) that the legacy /ns-api/oauth2/token path with
# application/x-www-form-urlencoded body — what the old wrapper used
# and what the v45 probe still uses — is NOT what the v2 engine should
# use for password-grant token issuance against Viirtue. The correct
# v2 endpoint is /ns-api/v2/tokens with an application/json body.
# Verified working via Postman against portal.viirtue.com.
NS_TOKEN_PATH = "/ns-api/v2/tokens"


def _q(segment: str) -> str:
    return quote(segment, safe="")


def domains_path() -> str:
    return f"{NS_API_BASE}/domains"


def domain_path(domain: str) -> str:
    return f"{NS_API_BASE}/domains/{_q(domain)}"


def addresses_path(domain: str) -> str:
    return f"{NS_API_BASE}/domains/{_q(domain)}/addresses"


def address_path(domain: str, address_id: str) -> str:
    return f"{NS_API_BASE}/domains/{_q(domain)}/addresses/{_q(address_id)}"


# Phase 2-ii endpoints.
def phone_numbers_path(domain: str) -> str:
    return f"{NS_API_BASE}/domains/{_q(domain)}/phonenumbers"


def phone_number_detail_path(domain: str, phonenumber: str) -> str:
    return f"{NS_API_BASE}/domains/{_q(domain)}/phonenumbers/{_q(phonenumber)}"


def time_frames_path(domain: str) -> str:
    return f"{NS_API_BASE}/domains/{_q(domain)}/timeframes"


# Note (Phase 2-ii.5): time_frame_detail_path removed. The list endpoint
# returns the full nested shape for both ``always`` and ``days-of-week``
# discriminator values; no detail-endpoint enrichment is needed.


def dial_rules_path(domain: str) -> str:
    """Dial rules live under the domain's dial plan.

    The dial-plan name is conventionally the domain name itself for in-domain
    dial plans, so the path has two ``{domain}`` segments. Phase 2-ii treats
    "the in-domain dial plan named after the domain" as the only kind of
    dial plan we capture; cross-domain or shared dial plans are out of scope
    for now.
    """
    return f"{NS_API_BASE}/domains/{_q(domain)}/dialplans/{_q(domain)}/dialrules"


def dial_rule_detail_path(domain: str, dialrule_id: str) -> str:
    """Detail/update endpoint for one dial rule.

    Per spec NETSAPIENS_API_SPEC.md §6.16:
    ``PUT /domains/{d}/dialplans/{p}/dialrules/{id}``. The in-domain
    plan name == the domain name (same convention as ``dial_rules_path``).
    """
    return f"{NS_API_BASE}/domains/{_q(domain)}/dialplans/{_q(domain)}/dialrules/{_q(dialrule_id)}"


# Phase 2-iii endpoints.
def users_path(domain: str) -> str:
    return f"{NS_API_BASE}/domains/{_q(domain)}/users"


def user_detail_path(domain: str, ext: str) -> str:
    return f"{NS_API_BASE}/domains/{_q(domain)}/users/{_q(ext)}"


def user_answer_rules_path(domain: str, ext: str) -> str:
    return f"{NS_API_BASE}/domains/{_q(domain)}/users/{_q(ext)}/answerrules"


def user_answer_rule_detail_path(domain: str, ext: str, time_frame: str) -> str:
    """Path to one answer rule — addressed by its time-frame (PUT update)."""
    return f"{NS_API_BASE}/domains/{_q(domain)}/users/{_q(ext)}/answerrules/{_q(time_frame)}"


def auto_attendants_path(domain: str) -> str:
    return f"{NS_API_BASE}/domains/{_q(domain)}/autoattendants"


def auto_attendant_detail_path(domain: str, user_ext: str, prompt_id: str) -> str:
    """Phase 2-iii.5 D1: canonical fetch URL for one AA menu-tree node.

    Derived from identity fields ``(user_ext, prompt_id)`` per Section
    1 D1. NEVER use the discovery record's ``read_path`` — Viirtue
    ships an ``/attendants/...`` shape that is non-callable as-is
    (confirmed 404 in probe Q4). This path follows the v45 spec §6.11
    documented shape.
    """
    return f"{NS_API_BASE}/domains/{_q(domain)}/users/{_q(user_ext)}/autoattendants/{_q(prompt_id)}"


def call_queues_path(domain: str) -> str:
    return f"{NS_API_BASE}/domains/{_q(domain)}/callqueues"


def call_queue_detail_path(domain: str, ext: str) -> str:
    return f"{NS_API_BASE}/domains/{_q(domain)}/callqueues/{_q(ext)}"


def call_queue_agents_path(domain: str, ext: str) -> str:
    """Per-queue agent membership endpoint (Phase 3-MVP queue_agent write)."""
    return f"{NS_API_BASE}/domains/{_q(domain)}/callqueues/{_q(ext)}/agents"


def agents_path(domain: str) -> str:
    """Bulk agents endpoint — one GET per domain regardless of queue count
    (Section 4 D3). Per-queue endpoint
    ``/domains/{d}/callqueues/{ext}/agents`` returns the same records
    minus ``queue_list`` / ``queue_list_status`` summary fields.
    """
    return f"{NS_API_BASE}/domains/{_q(domain)}/agents"


# Phase 2-iv endpoints.
def phones_path(domain: str) -> str:
    """Path to the /domains/{d}/phones list endpoint."""
    return f"{NS_API_BASE}/domains/{_q(domain)}/phones"


def user_devices_path(domain: str, ext: str) -> str:
    """Path to the /domains/{d}/users/{ext}/devices list endpoint."""
    return f"{NS_API_BASE}/domains/{_q(domain)}/users/{_q(ext)}/devices"


def user_device_detail_path(domain: str, ext: str, device: str) -> str:
    """Path to a single device — /domains/{d}/users/{ext}/devices/{device}."""
    return f"{NS_API_BASE}/domains/{_q(domain)}/users/{_q(ext)}/devices/{_q(device)}"


def user_greetings_path(domain: str, ext: str) -> str:
    """Path to the /domains/{d}/users/{ext}/greetings endpoint (audio upload)."""
    return f"{NS_API_BASE}/domains/{_q(domain)}/users/{_q(ext)}/greetings"


def cdrs_path() -> str:
    """Call Detail Records list endpoint (NetInsights office-manager
    call-history view). Not domain-scoped in the path — the credential's
    own visibility governs which CDRs are returned, and date-range +
    type filtering is done via query params (datetime-start,
    datetime-end, start, limit, type)."""
    return f"{NS_API_BASE}/cdrs"


def platform_phone_detail_path(mac: str) -> str:
    """Platform-level phone provisioning record by MAC (NOT
    domain-scoped). Read returns only ``ndphostname``; write accepts
    ``device-provisioning-registration-core-server`` and
    ``device-models-overrides-blob`` — the only API path on which
    those fields persist for our credential. Reads of the written
    values land via ``/users/{ext}/devices/{name}`` or the
    ``/domains/{d}/phones`` row for the MAC (probe-confirmed
    2026-05-23)."""
    return f"{NS_API_BASE}/phones/{_q(mac)}"
