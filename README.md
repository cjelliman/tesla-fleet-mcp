# Tesla Fleet Management MCP Server

A Dockerized, token-secured **Model Context Protocol (MCP)** server wrapping the **Tesla Fleet API** so AI assistants and MCP clients can monitor and control your Tesla vehicle(s).

## Features

- **Token Security (Fail-Closed):** Protects the `/mcp` Streamable HTTP endpoint with constant-time (`hmac.compare_digest`) Bearer Token (`Authorization: Bearer <token>`) or `X-API-Key` validation. Supports multiple labeled client tokens for easy rotation and audit logging.
- **Complete Vehicle Monitoring & Control:** 26 MCP tools and 2 MCP resources covering fleet discovery, live telemetry, wake-up polling, doors/trunks/windows, Sentry Mode, climate/seats/steering wheel, charging controls, navigation sharing, nearby Superchargers, and a generic Fleet command escape hatch.
- **Automatic Tesla OAuth2 Token Rotation:** Refreshes expired Tesla access tokens behind an `asyncio.Lock` and persists rotated refresh tokens atomically to a Docker volume (`/data/tokens.json`).
- **Signed Vehicle Command Proxy Ready:** Includes a companion `docker-compose.proxy.yml` running Tesla's official `tesla/vehicle-command` HTTP proxy on an internal Docker network for end-to-end cryptographic command signing.
- **Hardened Docker Deployment:** Non-root container, read-only root filesystem, dropped Linux capabilities, `no-new-privileges`, and built-in `/health` check.

---

## Quick Start

### 1. Configure environment variables

```bash
cp .env.example .env
```

Generate a strong access token for your MCP server and paste it into `MCP_AUTH_TOKENS` in `.env`:

```bash
openssl rand -hex 32
```

Populate your Tesla Fleet API credentials in `.env`:
- `TESLA_REGION`: `na` (North America / APAC), `eu` (EMEA), or `cn` (China)
- `TESLA_CLIENT_ID`, `TESLA_CLIENT_SECRET`, and `TESLA_REFRESH_TOKEN` *(recommended for automatic renewal — run `python3 scripts/get-tesla-token.py` to generate a refresh token interactively)* — or `TESLA_ACCESS_TOKEN`
- `TESLA_DEFAULT_VIN` *(optional — lets you omit the VIN in tool calls if you have one Tesla)*

### 2. Deploy with Docker Compose

#### Option A: Standalone (direct Fleet API)

```bash
# Build locally
docker compose up -d --build

# Or pull the prebuilt image from GitHub Container Registry (ghcr.io)
docker compose pull && docker compose up -d
```

#### Option B: With Tesla Vehicle Command HTTP Proxy *(recommended for modern Teslas)*

Most modern Tesla vehicles require commands (lock/unlock, climate, charging, trunk, etc.) to be cryptographically signed using your paired virtual key:

1. Generate the internal TLS certificate and EC keypair:
   ```bash
   chmod +x scripts/generate-proxy-certs.sh
   ./scripts/generate-proxy-certs.sh
   ```
2. Host `config/com.tesla.3p.public-key.pem` at `https://<your-domain>/.well-known/appspecific/com.tesla.3p.public-key.pem` and pair the virtual key with your vehicle (`https://tesla.com/_ak/<your-domain>`).
3. Launch both the MCP server and the signing proxy together:
   ```bash
   docker compose -f docker-compose.yml -f docker-compose.proxy.yml up -d --build
   ```

### 3. Verify health & authentication

```bash
# Health check (unauthenticated)
curl http://127.0.0.1:8080/health

# Confirm unauthorized requests are rejected (expect HTTP 401)
curl -i -X POST http://127.0.0.1:8080/mcp

# Confirm authorized MCP initialize handshake
curl -i -X POST http://127.0.0.1:8080/mcp \
  -H "Authorization: Bearer <YOUR_MCP_TOKEN>" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"curl","version":"1.0"}}}'
```

---

## Connecting an MCP Client

Configure your MCP client (e.g., Antigravity, Cursor, Claude Desktop via remote/Streamable HTTP) with:

```json
{
  "mcpServers": {
    "tesla-fleet": {
      "url": "http://127.0.0.1:8080/mcp",
      "headers": {
        "Authorization": "Bearer <YOUR_MCP_TOKEN>"
      }
    }
  }
}
```

> **Tip:** If exposing the server beyond `localhost`, place it behind a TLS-terminating reverse proxy (Caddy, Nginx, Traefik, or Cloudflare Tunnel) so your MCP Bearer token is encrypted in transit.

---

## Available MCP Tools

| Category | Tools |
|---|---|
| **Fleet & Telemetry** | `list_vehicles`, `get_vehicle`, `get_vehicle_data`, `get_vehicle_summary`, `wake_up`, `get_fleet_status` |
| **Security & Access** | `lock_doors`, `unlock_doors`, `actuate_trunk`, `set_sentry_mode`, `honk_horn`, `flash_lights`, `control_windows` |
| **Climate** | `start_climate`, `stop_climate`, `set_climate_temperatures`, `set_seat_heater`, `set_steering_wheel_heater`, `set_preconditioning_max` |
| **Charging** | `open_charge_port`, `close_charge_port`, `start_charging`, `stop_charging`, `set_charge_limit`, `set_charging_amps` |
| **Navigation & Sites** | `send_navigation_destination`, `get_nearby_charging_sites` |
| **Advanced** | `execute_fleet_command` |

### MCP Resources
- `tesla://vehicles` — JSON list of vehicles on your account
- `tesla://vehicle/{vin}/summary` — Concise battery, climate, security, and drive telemetry summary

---

## Local Development & Testing

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
pytest -v
```
