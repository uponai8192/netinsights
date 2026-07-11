"""Repeatable bootstrap for the abc live-dev environment.

Recreates the rows that live-recon / migration runs depend on after a
dev-database loss (the Docker ``postgres_data`` volume being recreated
wipes the ``migrator`` database). Idempotent — safe to re-run; every
row is upserted by a fixed id.

Creates / upserts:
  - tenant   1b426d3c-19af-49b1-8e86-0c6536006bbb
  - a uponai_admin bootstrap user (owns the credential + mapping rows)
  - source platform credential      (Viirtue)
  - destination platform credential (Atlantech)
  - the abc domain mapping  abcrefrigeration.com -> abcrefrigeration.com.myvoip
    with both credentials linked

Secrets are NOT hardcoded. They are read in priority order:
  1. $ABC_CREDS_JSON          — the full JSON object (below)
  2. /tmp/abc_creds.json      — the same JSON in a file
  3. discrete env vars        — ABC_SOURCE_* / ABC_DEST_*:
       ABC_SOURCE_CLIENT_ID  ABC_SOURCE_CLIENT_SECRET
       ABC_SOURCE_USERNAME   ABC_SOURCE_PASSWORD
       ABC_DEST_CLIENT_ID    ABC_DEST_CLIENT_SECRET
       ABC_DEST_USERNAME     ABC_DEST_PASSWORD
       (ABC_SOURCE_BASE_URL / ABC_DEST_BASE_URL optional — see defaults)

Every lookup consults the process environment AND apps/api/.env (the
process env wins) — `uv run` does not export .env, so the script reads
it directly. Keep the abc credentials in apps/api/.env if you prefer.

JSON shape (``base_url`` optional — defaults to the known portal URL):
  {
    "source":      {"base_url": "...", "client_id": "...",
                    "client_secret": "...", "username": "...", "password": "..."},
    "destination": {"base_url": "...", "client_id": "...",
                    "client_secret": "...", "username": "...", "password": "..."}
  }

NOTE: ATLANTECH_PORTAL_PASSWORD is a SEPARATE secret — the AA portal
designer login, not a NetSapiens API credential — and is not read here.

The creds file lives in /tmp — outside the repo. NEVER commit it.
Secret values are never printed or logged by this script.

Prerequisites: schema at head and KMS available (``just bootstrap-kms``
for LocalStack dev). The ``just bootstrap-live-dev`` recipe runs
``alembic upgrade head`` first so a fresh Docker postgres_data volume
(which starts at zero schema) is brought up cleanly. **Prefer the just
recipe** over invoking this script directly — running this module on a
behind-schema DB raises ``UndefinedColumnError`` from the inserts.

Usage:
    just bootstrap-live-dev                          # canonical entry
    uv run python -m scripts.bootstrap_live_dev      # if schema is known current
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from uuid import UUID

from sqlalchemy import text

from app.db.session import async_session_factory
from app.services.encryption import encrypt_credential

TENANT_ID = UUID("1b426d3c-19af-49b1-8e86-0c6536006bbb")
SOURCE_CREDENTIAL_ID = UUID("b4b8b27e-5243-4e32-9d6c-8280be1b148b")
DEST_CREDENTIAL_ID = UUID("cd67e7db-0575-4688-9a54-87eb18c8d17a")
MAPPING_ID = UUID("f3f8d137-d9b7-4072-b1ed-e31110973f2d")
BOOTSTRAP_USER_EXTERNAL_ID = "bootstrap-live-dev"

ABC_SOURCE_DOMAIN = "abcrefrigeration.com"
ABC_DEST_DOMAIN = "abcrefrigeration.com.myvoip"
# Atlantech provisionable server-profile SHORT-NAME for abc — must
# match a ``name`` from ``GET /ns-api/v2/phones/servers``. The device
# record only references the profile name; the portal/NDP module
# resolves the real outbound-proxy FQDN at render time (here:
# ``core1-rkv.uc.atlantech.net``). Writing the FQDN directly breaks
# the name-to-profile lookup ("API failed to return the outbound
# proxy" in the Manual/Softphone view).
ABC_DEST_PROVISIONING_CORE_SERVER = "core1-rkv"

# Operator-supplied creds file. Lives in /tmp (outside the repo) — never committed.
CREDS_FILE = Path("/tmp/abc_creds.json")
_REQUIRED_SECRET_KEYS = ("client_id", "client_secret", "username", "password")
_DEFAULT_BASE_URL = {
    "source": "https://portal.viirtue.com",
    "destination": "https://portal.uc.atlantech.net",
}
# Discrete env-var fallback (priority 3) — role → ABC_<ROLE>_* prefix.
_ENV_PREFIX = {"source": "ABC_SOURCE", "destination": "ABC_DEST"}


def _validate(creds: dict, origin: str) -> dict:
    """Raise if any source/destination secret key is missing or empty."""
    for role in ("source", "destination"):
        block = creds.get(role)
        if not isinstance(block, dict):
            raise SystemExit(f"credentials from {origin}: missing the {role!r} object")
        for key in _REQUIRED_SECRET_KEYS:
            if not isinstance(block.get(key), str) or not block[key]:
                raise SystemExit(f"credentials from {origin}: {role}.{key} is missing or empty")
    return creds


def _dotenv_values() -> dict[str, str]:
    """Parse ``apps/api/.env`` (KEY=VALUE lines) as a fallback source.

    ``uv run`` does NOT export ``.env`` into the process environment,
    so a value placed there is invisible to ``os.environ``. Read the
    file directly so an operator can keep the abc credentials in
    ``apps/api/.env`` and just run the bootstrap."""
    env_file = Path(__file__).resolve().parent.parent / ".env"
    values: dict[str, str] = {}
    if not env_file.exists():
        return values
    for raw in env_file.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def _creds_from_env(env: dict[str, str]) -> dict | None:
    """Build creds from the discrete ABC_SOURCE_* / ABC_DEST_* vars.

    Returns None when none are set (the env path is simply not used).
    Raises naming the exact missing variables when the set is partial."""
    creds: dict = {}
    any_set = False
    missing: list[str] = []
    for role, prefix in _ENV_PREFIX.items():
        block: dict = {}
        base_url = env.get(f"{prefix}_BASE_URL")
        if base_url:
            block["base_url"] = base_url
        for key in _REQUIRED_SECRET_KEYS:
            var = f"{prefix}_{key.upper()}"
            value = env.get(var)
            if value:
                any_set = True
                block[key] = value
            else:
                missing.append(var)
        creds[role] = block
    if not any_set:
        return None
    if missing:
        raise SystemExit(
            f"platform credentials are only partially set — missing: {', '.join(missing)}"
        )
    return creds


def _load_creds() -> dict:
    """Load + validate the platform creds, in priority order:
    $ABC_CREDS_JSON → /tmp/abc_creds.json → ABC_SOURCE_*/ABC_DEST_* vars.
    Each lookup consults the process env AND apps/api/.env (process
    env wins). Never echoes secret values."""
    # Process environment wins over apps/api/.env.
    env = {**_dotenv_values(), **os.environ}

    if env.get("ABC_CREDS_JSON"):
        try:
            creds = json.loads(env["ABC_CREDS_JSON"])
        except json.JSONDecodeError as exc:
            raise SystemExit(f"$ABC_CREDS_JSON is not valid JSON: {exc}") from exc
        print("loaded platform credentials from $ABC_CREDS_JSON")
        return _validate(creds, "$ABC_CREDS_JSON")

    if CREDS_FILE.exists():
        try:
            creds = json.loads(CREDS_FILE.read_text())
        except json.JSONDecodeError as exc:
            raise SystemExit(f"{CREDS_FILE} is not valid JSON: {exc}") from exc
        print(f"loaded platform credentials from {CREDS_FILE}")
        return _validate(creds, str(CREDS_FILE))

    env_creds = _creds_from_env(env)
    if env_creds is not None:
        print("loaded platform credentials from ABC_SOURCE_* / ABC_DEST_* vars")
        return _validate(env_creds, "environment")

    raise SystemExit(
        "No platform credentials found. Provide them by ONE of:\n"
        "  1. $ABC_CREDS_JSON  — the full JSON object\n"
        f"  2. {CREDS_FILE}  — the same JSON in a file (/tmp, never commit)\n"
        "  3. env vars:\n"
        "       ABC_SOURCE_CLIENT_ID  ABC_SOURCE_CLIENT_SECRET  "
        "ABC_SOURCE_USERNAME  ABC_SOURCE_PASSWORD\n"
        "       ABC_DEST_CLIENT_ID    ABC_DEST_CLIENT_SECRET    "
        "ABC_DEST_USERNAME    ABC_DEST_PASSWORD\n"
        "     (ABC_SOURCE_BASE_URL / ABC_DEST_BASE_URL optional)\n"
        'JSON shape: {"source": {client_id, client_secret, username, password}, '
        '"destination": {... same keys ...}}'
    )


def _secret_payload(block: dict) -> bytes:
    """The credential plaintext the NetSapiens client decrypts (auth.py)."""
    return json.dumps({k: block[k] for k in _REQUIRED_SECRET_KEYS}).encode("utf-8")


async def bootstrap(creds: dict) -> None:
    async with async_session_factory() as session:
        # 1. Tenant.
        await session.execute(
            text(
                "INSERT INTO tenants (id, name, slug, status, plan, default_user_password) "
                "VALUES (:id, 'UponAI Live-Dev', 'uponai-live-dev', 'active', 'standard', "
                "'Welcome1') "
                "ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name"
            ),
            {"id": TENANT_ID},
        )

        # 2. Bootstrap user — owns the credential + mapping rows
        #    (created_by_user_id is NOT NULL). uponai_admin → tenant_id NULL.
        user_id = await session.scalar(
            text(
                "INSERT INTO users (id, external_id, email, name, role, tenant_id) "
                "VALUES (gen_random_uuid(), :ext, :email, 'Live-Dev Bootstrap', "
                "'uponai_admin', NULL) "
                "ON CONFLICT (external_id) DO UPDATE SET email = EXCLUDED.email "
                "RETURNING id"
            ),
            {"ext": BOOTSTRAP_USER_EXTERNAL_ID, "email": "live-dev-bootstrap@uponai.local"},
        )

        # 3 + 4. Platform credentials — encrypted envelope per credential.
        for role, cred_id in (
            ("source", SOURCE_CREDENTIAL_ID),
            ("destination", DEST_CREDENTIAL_ID),
        ):
            block = creds[role]
            base_url = block.get("base_url") or _DEFAULT_BASE_URL[role]
            envelope = encrypt_credential(_secret_payload(block))
            core_server = ABC_DEST_PROVISIONING_CORE_SERVER if role == "destination" else None
            await session.execute(
                text(
                    "INSERT INTO platform_credentials "
                    "(id, tenant_id, label, role, base_url, auth_method, "
                    " encrypted_dek, encrypted_payload, iv, auth_tag, "
                    " provisioning_core_server, created_by_user_id) "
                    "VALUES (:id, :tid, :label, :role, :base_url, 'oauth2_password_grant', "
                    " :dek, :payload, :iv, :tag, :core_server, :uid) "
                    "ON CONFLICT (id) DO UPDATE SET "
                    " base_url = EXCLUDED.base_url, "
                    " encrypted_dek = EXCLUDED.encrypted_dek, "
                    " encrypted_payload = EXCLUDED.encrypted_payload, "
                    " iv = EXCLUDED.iv, auth_tag = EXCLUDED.auth_tag, "
                    " provisioning_core_server = EXCLUDED.provisioning_core_server, "
                    " deleted_at = NULL"
                ),
                {
                    "id": cred_id,
                    "tid": TENANT_ID,
                    "label": f"abc {role}",
                    "role": role,
                    "base_url": base_url,
                    "dek": envelope.encrypted_dek,
                    "payload": envelope.encrypted_payload,
                    "iv": envelope.iv,
                    "tag": envelope.auth_tag,
                    "core_server": core_server,
                    "uid": user_id,
                },
            )

        # 5. abc domain mapping, both credentials linked.
        await session.execute(
            text(
                "INSERT INTO domain_mappings "
                "(id, tenant_id, source_domain, destination_domain, same_domain_name, "
                " postscript_strategy, source_credential_id, destination_credential_id, "
                " created_by_user_id) "
                "VALUES (:id, :tid, :src, :dst, false, 'keep', :scid, :dcid, :uid) "
                "ON CONFLICT (id) DO UPDATE SET "
                " source_domain = EXCLUDED.source_domain, "
                " destination_domain = EXCLUDED.destination_domain, "
                " source_credential_id = EXCLUDED.source_credential_id, "
                " destination_credential_id = EXCLUDED.destination_credential_id, "
                " deleted_at = NULL"
            ),
            {
                "id": MAPPING_ID,
                "tid": TENANT_ID,
                "src": ABC_SOURCE_DOMAIN,
                "dst": ABC_DEST_DOMAIN,
                "scid": SOURCE_CREDENTIAL_ID,
                "dcid": DEST_CREDENTIAL_ID,
                "uid": user_id,
            },
        )

        await session.commit()

    print("live-dev environment bootstrapped:")
    print(f"  tenant       {TENANT_ID}")
    print(f"  source cred  {SOURCE_CREDENTIAL_ID}")
    print(f"  dest cred    {DEST_CREDENTIAL_ID}")
    print(f"  mapping      {MAPPING_ID}  {ABC_SOURCE_DOMAIN} -> {ABC_DEST_DOMAIN}")
    print("next: run the abc preflight to get a fresh preflight_run_id.")


def main() -> None:
    asyncio.run(bootstrap(_load_creds()))


if __name__ == "__main__":
    main()
