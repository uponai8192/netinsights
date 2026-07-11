"""Provision a Manual Softphone device for an existing user + print the SIP
credentials needed to register a softphone app.

Run on the EC2 worker:
    sudo docker exec -i nsmigrator-celery-worker python -m scripts.provision_softphone

Edit the four CONFIG values below before running.

Steps:
  1. Look up the destination credential from domain_mappings.destination_domain.
  2. POST /ns-api/v2/domains/{D}/users/{ext}/devices to create the softphone.
  3. GET the device back to read auto-generated SIP creds.
  4. GET the domain detail for the outbound-proxy value.
  5. Print everything as a credential block for the operator to hand off.

On Atlantech, ``device-provisioning-registration-core-server`` on the
destination domain is reseller-locked at the v2 API write but READS fine.
If the value isn't populated on the domain, the script falls back to
reading the device's own copy of the field. If both are empty, prints a
clear MANUAL ACTION note so the operator knows to set it once at the
domain template level in the portal.
"""

from __future__ import annotations

import asyncio
import sys
from contextlib import suppress

from sqlalchemy import text

from app.cache import get_redis
from app.db.session import async_session_factory
from app.db.tenant_context import set_tenant
from app.engine.netsapiens.client import NetSapiensClient
from app.engine.netsapiens.errors import NetSapiensError
from app.engine.netsapiens.paths import (
    domain_path,
    user_device_detail_path,
    user_devices_path,
)

# ===== CONFIG — edit these four values =====================================
DEST_DOMAIN = "123medicaltransport.com.myvoip"
USER_EXT = "202"
DEVICE_NAME = "softphone1"  # the device record name (lowercase, no spaces)
# Atlantech's manual-softphone dropdown value. If "Manual Softphone" doesn't
# match Atlantech's spelling, look at an existing softphone device's
# device-models-model field and use that string verbatim.
DEVICE_MODEL = "Manual Softphone"
# ===========================================================================


async def main() -> int:
    async with async_session_factory() as session:
        row = (
            await session.execute(
                text(
                    "SELECT tenant_id, destination_credential_id "
                    "FROM domain_mappings "
                    "WHERE destination_domain = :d "
                    "AND deleted_at IS NULL LIMIT 1"
                ),
                {"d": DEST_DOMAIN},
            )
        ).one_or_none()
        if row is None:
            print(f"ERROR: no domain_mapping for destination_domain={DEST_DOMAIN!r}")
            return 1
        tenant_id, cred_id = row
        set_tenant(tenant_id)
        client = await NetSapiensClient.from_credential(cred_id, session, get_redis())

        # Step 1: try to create the device. If it already exists we'll
        # GET-and-print without re-creating.
        device_detail_path = user_device_detail_path(DEST_DOMAIN, USER_EXT, DEVICE_NAME)
        device_collection_path = user_devices_path(DEST_DOMAIN, USER_EXT)
        try:
            existing = await client._request_json("GET", device_detail_path)
            print(
                f"NOTE: device {DEVICE_NAME!r} already exists for user {USER_EXT} "
                "on this domain. Skipping create; reading existing creds."
            )
            device = existing
        except NetSapiensError:
            print(f"Creating Manual Softphone device {DEVICE_NAME!r} for user {USER_EXT}...")
            create_body: dict[str, object] = {
                "synchronous": "yes",
                "device": DEVICE_NAME,
                "device-models-model": DEVICE_MODEL,
            }
            try:
                await client._request_json("POST", device_collection_path, json_body=create_body)
            except NetSapiensError as exc:
                print(f"ERROR creating device: {exc}")
                print(
                    "If the model string is wrong (Atlantech may use a different "
                    f"spelling than {DEVICE_MODEL!r}), look at an existing softphone "
                    "in the same domain for the correct value:\n"
                    f"  GET {device_collection_path}\n"
                    "and copy its device-models-model field verbatim."
                )
                return 1
            # Re-read for auto-generated SIP creds.
            device = await client._request_json("GET", device_detail_path)

        # Step 2: outbound proxy. Try domain first, then fall back to the
        # device's own field, then to None.
        outbound_proxy: str | None = None
        with suppress(NetSapiensError):
            domain_detail = await client._request_json("GET", domain_path(DEST_DOMAIN))
            outbound_proxy = (
                domain_detail.get("device-provisioning-registration-core-server") or None
            )
        if not outbound_proxy:
            outbound_proxy = device.get("device-provisioning-registration-core-server") or None

        # Step 3: print the cred block.
        sip_username = device.get("device-sip-registration-username") or ""
        sip_password = device.get("device-sip-registration-password") or ""
        sip_domain = DEST_DOMAIN

        print()
        print("=" * 70)
        print(f"  Manual Softphone credentials for user {USER_EXT} @ {DEST_DOMAIN}")
        print("=" * 70)
        print(f"  Device name:        {DEVICE_NAME}")
        print(f"  Device model:       {device.get('device-models-model')!r}")
        print(f"  SIP Username:       {sip_username}")
        print(f"  SIP Password:       {sip_password}")
        print(f"  SIP Domain (URI):   {sip_domain}")
        print(f"  Outbound Proxy:     {outbound_proxy or '(not set)'}")
        print("=" * 70)
        if not outbound_proxy:
            print()
            print(
                "MANUAL ACTION: the destination domain does not have "
                "device-provisioning-registration-core-server set. The softphone "
                "won't know where to register without an outbound proxy. Set the "
                "value at the domain or device-template level in the Atlantech "
                "portal — the field is reseller-locked at the v2 API for writes."
            )
        return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
