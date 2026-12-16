"""Tesla Fleet Management MCP Server tools, resources, and ASGI application factory."""

from __future__ import annotations

import contextlib
import json
import logging
from collections.abc import AsyncIterator
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route
from starlette.types import ASGIApp

from tesla_mcp import __version__
from tesla_mcp.auth import BearerTokenAuthMiddleware, TokenAuthenticator
from tesla_mcp.config import Settings
from tesla_mcp.tesla_client import TeslaAPIError, TeslaFleetClient

logger = logging.getLogger(__name__)

SEAT_HEATER_MAP: dict[str, int] = {
    "front_left": 0,
    "driver": 0,
    "front_right": 1,
    "passenger": 1,
    "rear_left": 2,
    "rear_center": 4,
    "rear_right": 5,
    "third_row_left": 6,
    "third_row_right": 7,
}


def _format_result(data: dict[str, Any]) -> str:
    return json.dumps(data, indent=2, default=str)


def _format_error(exc: TeslaAPIError) -> str:
    return json.dumps(exc.to_dict(), indent=2, default=str)


def build_mcp_server(settings: Settings, client: TeslaFleetClient) -> FastMCP:
    """Create and register all Tesla Fleet Management MCP tools and resources."""
    allowed_hosts = settings.parsed_allowed_hosts()
    allowed_origins = settings.parsed_allowed_origins()
    transport_security = (
        TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=allowed_hosts,
            allowed_origins=allowed_origins,
        )
        if allowed_hosts
        else TransportSecuritySettings(enable_dns_rebinding_protection=False)
    )

    mcp = FastMCP(
        name="tesla-fleet-mcp",
        instructions=(
            "Tesla Fleet Management MCP server for monitoring and controlling your Tesla vehicles. "
            "Start with list_vehicles to find the vehicle VIN if none is known. "
            "If a vehicle is asleep (408 error), call wake_up(wait_until_online=True) before sending commands."
        ),
        host=settings.host,
        port=settings.port,
        stateless_http=settings.mcp_stateless_http,
        streamable_http_path=settings.mcp_path,
        transport_security=transport_security,
    )

    async def _run(coro: Any) -> str:
        try:
            return _format_result(await coro)
        except TeslaAPIError as exc:
            return _format_error(exc)

    # =========================================================================
    # Fleet Discovery & Telemetry
    # =========================================================================

    @mcp.tool()
    async def list_vehicles(page: int | None = None, per_page: int | None = None) -> str:
        """List all Tesla vehicles accessible on the authenticated Fleet API account.

        Returns vehicle VINs, display names, IDs, and current online/asleep state.
        """
        return await _run(client.list_vehicles(page=page, per_page=per_page))

    @mcp.tool()
    async def get_vehicle(vin: str | None = None) -> str:
        """Get basic metadata and online/asleep state for a vehicle without waking it up.

        Args:
            vin: 17-character vehicle VIN (optional if TESLA_DEFAULT_VIN is configured).
        """
        return await _run(client.get_vehicle(vin))

    @mcp.tool()
    async def get_vehicle_data(
        vin: str | None = None,
        endpoints: list[str] | None = None,
    ) -> str:
        """Fetch live telemetry for an online vehicle (battery, climate, locks, location, tires).

        Args:
            vin: 17-character vehicle VIN (optional if TESLA_DEFAULT_VIN is configured).
            endpoints: Optional list of specific data sections to retrieve, e.g.
                ['charge_state', 'climate_state', 'vehicle_state', 'drive_state', 'location_data'].
        """
        return await _run(client.get_vehicle_data(vin, endpoints=endpoints))

    @mcp.tool()
    async def get_vehicle_summary(vin: str | None = None) -> str:
        """Fetch a concise human-readable summary of the vehicle's battery, climate, locks, and state.

        Args:
            vin: 17-character vehicle VIN (optional if TESLA_DEFAULT_VIN is configured).
        """
        try:
            raw = await client.get_vehicle_data(vin)
        except TeslaAPIError as exc:
            return _format_error(exc)

        resp = raw.get("response") or {}
        charge = resp.get("charge_state") or {}
        climate = resp.get("climate_state") or {}
        vstate = resp.get("vehicle_state") or {}
        drive = resp.get("drive_state") or {}

        summary = {
            "vin": resp.get("vin"),
            "display_name": resp.get("display_name"),
            "state": resp.get("state"),
            "battery": {
                "level_percent": charge.get("battery_level"),
                "usable_level_percent": charge.get("usable_battery_level"),
                "range_miles": charge.get("battery_range"),
                "charging_state": charge.get("charging_state"),
                "charge_limit_percent": charge.get("charge_limit_soc"),
                "charge_port_open": charge.get("charge_port_door_open"),
                "minutes_to_full_charge": charge.get("minutes_to_full_charge"),
                "charger_power_kw": charge.get("charger_power"),
            },
            "climate": {
                "is_climate_on": climate.get("is_climate_on"),
                "inside_temp_c": climate.get("inside_temp"),
                "outside_temp_c": climate.get("outside_temp"),
                "driver_temp_setting_c": climate.get("driver_temp_setting"),
                "passenger_temp_setting_c": climate.get("passenger_temp_setting"),
                "defrost_mode": climate.get("defrost_mode"),
            },
            "security": {
                "locked": vstate.get("locked"),
                "sentry_mode": vstate.get("sentry_mode"),
                "valet_mode": vstate.get("valet_mode"),
                "odometer_miles": vstate.get("odometer"),
                "car_version": vstate.get("car_version"),
            },
            "drive": {
                "shift_state": drive.get("shift_state"),
                "speed_mph": drive.get("speed"),
                "latitude": drive.get("latitude"),
                "longitude": drive.get("longitude"),
            },
        }
        return _format_result(summary)

    @mcp.tool()
    async def wake_up(
        vin: str | None = None,
        wait_until_online: bool = True,
        timeout_seconds: int = 45,
    ) -> str:
        """Wake a sleeping Tesla vehicle so it can accept commands and return live data.

        Args:
            vin: 17-character vehicle VIN (optional if TESLA_DEFAULT_VIN is configured).
            wait_until_online: If True, polls until state == 'online' or timeout is reached.
            timeout_seconds: Maximum seconds to wait when wait_until_online is True (default 45).
        """
        return await _run(
            client.wake_up(
                vin,
                wait_until_online=wait_until_online,
                timeout_seconds=timeout_seconds,
            )
        )

    @mcp.tool()
    async def get_fleet_status(vins: list[str]) -> str:
        """Check whether virtual keys and signed command protocols are required/paired for VINs.

        Args:
            vins: List of 17-character vehicle VINs to inspect.
        """
        return await _run(client.get_fleet_status(vins))

    # =========================================================================
    # Security & Access Controls
    # =========================================================================

    @mcp.tool()
    async def lock_doors(vin: str | None = None) -> str:
        """Lock all doors on the vehicle."""
        return await _run(client.send_command("door_lock", vin))

    @mcp.tool()
    async def unlock_doors(vin: str | None = None) -> str:
        """Unlock all doors on the vehicle."""
        return await _run(client.send_command("door_unlock", vin))

    @mcp.tool()
    async def actuate_trunk(
        which_trunk: Literal["front", "rear"],
        vin: str | None = None,
    ) -> str:
        """Open (or close, if powered rear trunk) the front frunk or rear trunk.

        Args:
            which_trunk: Either 'front' (frunk) or 'rear' (trunk).
            vin: 17-character vehicle VIN (optional if TESLA_DEFAULT_VIN is configured).
        """
        return await _run(
            client.send_command("actuate_trunk", vin, payload={"which_trunk": which_trunk})
        )

    @mcp.tool()
    async def set_sentry_mode(on: bool, vin: str | None = None) -> str:
        """Enable or disable Sentry Mode security recording.

        Args:
            on: True to enable Sentry Mode, False to disable.
            vin: 17-character vehicle VIN (optional if TESLA_DEFAULT_VIN is configured).
        """
        return await _run(client.send_command("set_sentry_mode", vin, payload={"on": on}))

    @mcp.tool()
    async def honk_horn(vin: str | None = None) -> str:
        """Honk the vehicle horn briefly."""
        return await _run(client.send_command("honk_horn", vin))

    @mcp.tool()
    async def flash_lights(vin: str | None = None) -> str:
        """Flash the vehicle headlights briefly."""
        return await _run(client.send_command("flash_lights", vin))

    @mcp.tool()
    async def control_windows(
        command: Literal["vent", "close"],
        lat: float = 0.0,
        lon: float = 0.0,
        vin: str | None = None,
    ) -> str:
        """Vent or close the vehicle windows.

        Args:
            command: 'vent' to crack windows open, or 'close' to close them (requires car proximity lat/lon).
            lat: Latitude near the vehicle (used by Tesla to validate 'close' command).
            lon: Longitude near the vehicle (used by Tesla to validate 'close' command).
            vin: 17-character vehicle VIN (optional if TESLA_DEFAULT_VIN is configured).
        """
        return await _run(
            client.send_command(
                "window_control",
                vin,
                payload={"command": command, "lat": lat, "lon": lon},
            )
        )

    # =========================================================================
    # Climate Controls
    # =========================================================================

    @mcp.tool()
    async def start_climate(vin: str | None = None) -> str:
        """Start climate preconditioning (HVAC)."""
        return await _run(client.send_command("auto_conditioning_start", vin))

    @mcp.tool()
    async def stop_climate(vin: str | None = None) -> str:
        """Stop climate preconditioning (HVAC)."""
        return await _run(client.send_command("auto_conditioning_stop", vin))

    @mcp.tool()
    async def set_climate_temperatures(
        driver_temp_c: float,
        passenger_temp_c: float | None = None,
        vin: str | None = None,
    ) -> str:
        """Set cabin target temperatures in degrees Celsius.

        Args:
            driver_temp_c: Driver target temperature in °C (typically 15.0 to 28.0).
            passenger_temp_c: Passenger target temperature in °C (defaults to driver_temp_c).
            vin: 17-character vehicle VIN (optional if TESLA_DEFAULT_VIN is configured).
        """
        p_temp = driver_temp_c if passenger_temp_c is None else passenger_temp_c
        return await _run(
            client.send_command(
                "set_temps",
                vin,
                payload={"driver_temp": driver_temp_c, "passenger_temp": p_temp},
            )
        )

    @mcp.tool()
    async def set_seat_heater(
        seat: Literal[
            "front_left",
            "front_right",
            "rear_left",
            "rear_center",
            "rear_right",
            "third_row_left",
            "third_row_right",
        ],
        level: int,
        vin: str | None = None,
    ) -> str:
        """Set a seat heater level (0 = off, 1 = low, 2 = medium, 3 = high).

        Args:
            seat: Seat position name (e.g. 'front_left', 'front_right', 'rear_left').
            level: Heating level from 0 (off) to 3 (high).
            vin: 17-character vehicle VIN (optional if TESLA_DEFAULT_VIN is configured).
        """
        if level < 0 or level > 3:
            return _format_error(
                TeslaAPIError("Seat heater level must be between 0 and 3.")
            )
        seat_index = SEAT_HEATER_MAP[seat]
        return await _run(
            client.send_command(
                "remote_seat_heater_request",
                vin,
                payload={"seat_position": seat_index, "level": level},
            )
        )

    @mcp.tool()
    async def set_steering_wheel_heater(on: bool, vin: str | None = None) -> str:
        """Turn the heated steering wheel on or off."""
        return await _run(
            client.send_command(
                "remote_steering_wheel_heater_request",
                vin,
                payload={"on": on},
            )
        )

    @mcp.tool()
    async def set_preconditioning_max(
        on: bool,
        manual_override: bool = False,
        vin: str | None = None,
    ) -> str:
        """Enable or disable max defrost / cabin preconditioning."""
        return await _run(
            client.send_command(
                "set_preconditioning_max",
                vin,
                payload={"on": on, "manual_override": manual_override},
            )
        )

    # =========================================================================
    # Charging Controls
    # =========================================================================

    @mcp.tool()
    async def open_charge_port(vin: str | None = None) -> str:
        """Open the charge port door (or unlock the charge cable if plugged in)."""
        return await _run(client.send_command("charge_port_door_open", vin))

    @mcp.tool()
    async def close_charge_port(vin: str | None = None) -> str:
        """Close the motorized charge port door."""
        return await _run(client.send_command("charge_port_door_close", vin))

    @mcp.tool()
    async def start_charging(vin: str | None = None) -> str:
        """Start charging the vehicle (must be plugged in and below charge limit)."""
        return await _run(client.send_command("charge_start", vin))

    @mcp.tool()
    async def stop_charging(vin: str | None = None) -> str:
        """Stop an active charging session."""
        return await _run(client.send_command("charge_stop", vin))

    @mcp.tool()
    async def set_charge_limit(percent: int, vin: str | None = None) -> str:
        """Set the vehicle's battery charge limit percentage (50 to 100).

        Args:
            percent: Target state of charge percentage (50-100).
            vin: 17-character vehicle VIN (optional if TESLA_DEFAULT_VIN is configured).
        """
        if percent < 50 or percent > 100:
            return _format_error(
                TeslaAPIError("Charge limit percent must be between 50 and 100.")
            )
        return await _run(
            client.send_command("set_charge_limit", vin, payload={"percent": percent})
        )

    @mcp.tool()
    async def set_charging_amps(charging_amps: int, vin: str | None = None) -> str:
        """Set the maximum AC charging current in amps (1 to 48).

        Args:
            charging_amps: Target charging amperage (1-48).
            vin: 17-character vehicle VIN (optional if TESLA_DEFAULT_VIN is configured).
        """
        if charging_amps < 1 or charging_amps > 48:
            return _format_error(
                TeslaAPIError("Charging amps must be between 1 and 48.")
            )
        return await _run(
            client.send_command(
                "set_charging_amps",
                vin,
                payload={"charging_amps": charging_amps},
            )
        )

    # =========================================================================
    # Navigation & Charging Discovery
    # =========================================================================

    @mcp.tool()
    async def send_navigation_destination(
        address: str,
        locale: str = "en-US",
        vin: str | None = None,
    ) -> str:
        """Send an address or place name to the Tesla in-car navigation system.

        Args:
            address: Destination street address, landmark, or 'lat,lon' string.
            locale: Locale code (default 'en-US').
            vin: 17-character vehicle VIN (optional if TESLA_DEFAULT_VIN is configured).
        """
        import time

        payload = {
            "type": "share_ext_content_raw",
            "locale": locale,
            "timestamp_ms": int(time.time() * 1000),
            "value": {"android.intent.extra.TEXT": address},
        }
        return await _run(client.send_command("share", vin, payload=payload))

    @mcp.tool()
    async def get_nearby_charging_sites(
        vin: str | None = None,
        count: int | None = None,
        radius: int | None = None,
        detail: bool | None = None,
    ) -> str:
        """List Tesla Superchargers and Destination Chargers near the vehicle.

        Args:
            vin: 17-character vehicle VIN (optional if TESLA_DEFAULT_VIN is configured).
            count: Maximum number of charging sites to return.
            radius: Search radius in miles.
            detail: Include extended site details if True.
        """
        return await _run(
            client.get_nearby_charging_sites(vin, count=count, radius=radius, detail=detail)
        )

    # =========================================================================
    # Generic Fleet Command Escape Hatch
    # =========================================================================

    @mcp.tool()
    async def execute_fleet_command(
        command: str,
        payload: dict[str, Any] | None = None,
        vin: str | None = None,
    ) -> str:
        """Execute any Tesla Fleet API vehicle command by endpoint name.

        Use this for advanced commands not covered by dedicated tools (e.g.
        'set_climate_keeper_mode', 'set_cabin_overheat_protection', 'schedule_software_update').

        Args:
            command: Fleet API command slug (lowercase letters, digits, underscores).
            payload: Optional JSON object body for the command.
            vin: 17-character vehicle VIN (optional if TESLA_DEFAULT_VIN is configured).
        """
        return await _run(client.send_command(command, vin, payload=payload))

    # =========================================================================
    # MCP Resources
    # =========================================================================

    @mcp.resource("tesla://vehicles")
    async def vehicles_resource() -> str:
        """JSON list of Tesla vehicles on the account."""
        return await list_vehicles()

    @mcp.resource("tesla://vehicle/{vin}/summary")
    async def vehicle_summary_resource(vin: str) -> str:
        """Concise live telemetry summary for a specific vehicle VIN."""
        return await get_vehicle_summary(vin=vin)

    return mcp


def create_app(
    settings: Settings | None = None,
    *,
    tesla_client: TeslaFleetClient | None = None,
) -> ASGIApp:
    """Create the complete token-secured ASGI application serving MCP + /health."""
    cfg = settings or Settings()
    owns_client = tesla_client is None
    client = tesla_client or TeslaFleetClient(cfg)
    mcp = build_mcp_server(cfg, client)
    mcp_http_app = mcp.streamable_http_app()

    @contextlib.asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncIterator[None]:
        async with mcp.session_manager.run():
            try:
                yield
            finally:
                if owns_client:
                    await client.aclose()

    async def health(_request: Request) -> JSONResponse:
        return JSONResponse(
            {
                "status": "ok",
                "service": "tesla-fleet-mcp",
                "version": __version__,
                "region": cfg.tesla_region,
                "command_proxy_enabled": client.has_command_proxy,
                "auth_enabled": bool(cfg.parsed_auth_tokens()),
            }
        )

    starlette_app = Starlette(
        routes=[
            Route("/health", endpoint=health, methods=["GET"]),
            Mount("/", app=mcp_http_app),
        ],
        lifespan=lifespan,
    )

    authenticator = TokenAuthenticator(cfg.parsed_auth_tokens())
    return BearerTokenAuthMiddleware(
        starlette_app,
        authenticator=authenticator,
        exempt_paths={"/health"},
        allow_insecure_no_auth=cfg.allow_insecure_no_auth,
    )
