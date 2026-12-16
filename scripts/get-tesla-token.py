#!/usr/bin/env python3
"""Interactive helper to obtain a Tesla Fleet API OAuth2 refresh_token and access_token.

Uses only the Python standard library so it can run directly with `python3 scripts/get-tesla-token.py`
without installing any dependencies.
"""

from __future__ import annotations

import getpass
import json
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

REGIONS = {
    "na": {
        "name": "North America & Asia-Pacific (excluding China)",
        "authorize_url": "https://auth.tesla.com/oauth2/v3/authorize",
        "token_url": "https://fleet-auth.prd.vn.cloud.tesla.com/oauth2/v3/token",
        "audience": "https://fleet-api.prd.na.vn.cloud.tesla.com",
    },
    "eu": {
        "name": "Europe, Middle East & Africa (EMEA)",
        "authorize_url": "https://auth.tesla.com/oauth2/v3/authorize",
        "token_url": "https://fleet-auth.prd.vn.cloud.tesla.com/oauth2/v3/token",
        "audience": "https://fleet-api.prd.eu.vn.cloud.tesla.com",
    },
    "cn": {
        "name": "China",
        "authorize_url": "https://auth.tesla.cn/oauth2/v3/authorize",
        "token_url": "https://auth.tesla.cn/oauth2/v3/token",
        "audience": "https://fleet-api.prd.cn.vn.cloud.tesla.com",
    },
}

DEFAULT_SCOPES = (
    "openid offline_access vehicle_device_data vehicle_cmds "
    "vehicle_charging_cmds vehicle_location"
)


def prompt_required(label: str, *, secret: bool = False) -> str:
    while True:
        val = getpass.getpass(f"{label}: ") if secret else input(f"{label}: ")
        val = val.strip()
        if val:
            return val
        print("  This field is required. Please try again.")


def extract_code_and_state(raw_input: str) -> tuple[str, str | None]:
    cleaned = raw_input.strip()
    if cleaned.startswith(("http://", "https://")) or "code=" in cleaned:
        parsed = urllib.parse.urlparse(cleaned)
        query = urllib.parse.parse_qs(parsed.query or cleaned)
        codes = query.get("code")
        if not codes or not codes[0]:
            raise ValueError("Could not find a 'code' query parameter in the pasted URL.")
        states = query.get("state")
        return codes[0].strip(), (states[0].strip() if states else None)
    return cleaned, None


def main() -> int:
    print("=== Tesla Fleet API OAuth2 Token Helper ===\n")

    region = ""
    while region not in REGIONS:
        region = (input("Region [na / eu / cn] (default: na): ").strip().lower() or "na")
        if region not in REGIONS:
            print("  Please enter 'na', 'eu', or 'cn'.")

    region_cfg = REGIONS[region]
    print(f"  Using {region_cfg['name']} ({region_cfg['audience']})\n")

    client_id = prompt_required("Tesla Client ID")
    client_secret = prompt_required("Tesla Client Secret", secret=True)
    redirect_uri = prompt_required("Registered Redirect URI (e.g. https://yourdomain.com/callback)")

    custom_scopes = input(f"Scopes (press Enter for default: {DEFAULT_SCOPES}): ").strip()
    scopes = custom_scopes or DEFAULT_SCOPES

    state = secrets.token_urlsafe(16)
    params = urllib.parse.urlencode(
        {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "scope": scopes,
            "state": state,
            "prompt": "login",
        }
    )
    auth_url = f"{region_cfg['authorize_url']}?{params}"

    print("\n--- Step 1: Authorize in Browser ---")
    print("Open this URL, sign in to Tesla, and approve the requested permissions:\n")
    print(auth_url)
    print()

    open_browser = input("Open this URL in your default browser now? [Y/n]: ").strip().lower()
    if open_browser in ("", "y", "yes"):
        webbrowser.open(auth_url)

    print("\n--- Step 2: Paste Callback URL (or Code) ---")
    print("After approving, Tesla will redirect your browser to your redirect_uri with ?code=...")
    raw_callback = prompt_required("Paste the full redirected URL (or just the 'code' value)")

    try:
        code, returned_state = extract_code_and_state(raw_callback)
    except ValueError as exc:
        print(f"\nError: {exc}", file=sys.stderr)
        return 1

    if returned_state is not None and returned_state != state:
        print(
            "\nWarning: Returned 'state' parameter does not match the generated state.",
            file=sys.stderr,
        )

    print("\n--- Step 3: Exchanging Code for Tokens ---")
    payload = json.dumps(
        {
            "grant_type": "authorization_code",
            "client_id": client_id,
            "client_secret": client_secret,
            "code": code,
            "redirect_uri": redirect_uri,
            "audience": region_cfg["audience"],
        }
    ).encode("utf-8")

    req = urllib.request.Request(
        region_cfg["token_url"],
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "tesla-fleet-mcp-token-helper/1.0",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            token_data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        print(f"\nToken exchange failed (HTTP {exc.code}):\n{body}", file=sys.stderr)
        return 1
    except urllib.error.URLError as exc:
        print(f"\nNetwork error contacting Tesla auth server: {exc}", file=sys.stderr)
        return 1

    refresh_token = token_data.get("refresh_token")
    access_token = token_data.get("access_token")
    expires_in = token_data.get("expires_in")

    print("\nSuccess! Add these environment variables to your .env or Hostinger panel:\n")
    print(f"TESLA_REGION={region}")
    print(f"TESLA_CLIENT_ID={client_id}")
    print(f"TESLA_CLIENT_SECRET={client_secret}")
    if refresh_token:
        print(f"TESLA_REFRESH_TOKEN={refresh_token}")
    else:
        print("# WARNING: No refresh_token was returned! Ensure 'offline_access' is enabled on your Tesla app.")
    if access_token:
        print(f"# Optional initial access token (expires in {expires_in}s):")
        print(f"TESLA_ACCESS_TOKEN={access_token}")

    print("\nReminder: Keep these tokens private and do not reuse the refresh token elsewhere.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
