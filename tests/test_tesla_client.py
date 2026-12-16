"""Tests for TeslaFleetClient routing, OAuth token refresh/rotation, and error hints."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx

from tesla_mcp.config import Settings
from tesla_mcp.tesla_client import TeslaAPIError, TeslaFleetClient


@pytest.mark.asyncio
async def test_command_routes_through_proxy_when_configured(tmp_path: Path) -> None:
    cfg = Settings(
        _env_file=None,
        mcp_auth_tokens="tok",
        tesla_region="na",
        tesla_access_token="initial-access",
        tesla_default_vin="5YJ3E1EA7KF000001",
        tesla_command_proxy_url="https://tesla-http-proxy:4443",
        tesla_token_store_path=str(tmp_path / "tokens.json"),
    )

    with respx.mock(assert_all_called=True) as router:
        fleet_route = router.get(
            "https://fleet-api.prd.na.vn.cloud.tesla.com/api/1/vehicles"
        ).mock(return_value=httpx.Response(200, json={"response": [{"vin": "5YJ3E1EA7KF000001"}]}))

        proxy_route = router.post(
            "https://tesla-http-proxy:4443/api/1/vehicles/5YJ3E1EA7KF000001/command/door_lock"
        ).mock(return_value=httpx.Response(200, json={"response": {"result": True, "reason": ""}}))

        client = TeslaFleetClient(cfg)
        try:
            vehicles = await client.list_vehicles()
            assert vehicles["response"][0]["vin"] == "5YJ3E1EA7KF000001"

            lock_res = await client.send_command("door_lock")
            assert lock_res["response"]["result"] is True
        finally:
            await client.aclose()

        assert fleet_route.called
        assert proxy_route.called


@pytest.mark.asyncio
async def test_oauth_refresh_on_401_and_persists_rotated_token(tmp_path: Path) -> None:
    token_file = tmp_path / "tokens.json"
    cfg = Settings(
        _env_file=None,
        mcp_auth_tokens="tok",
        tesla_region="eu",
        tesla_access_token="expired-token",
        tesla_refresh_token="old-refresh-token",
        tesla_client_id="client-123",
        tesla_client_secret="secret-456",
        tesla_token_store_path=str(token_file),
    )

    with respx.mock(assert_all_called=True) as router:
        vehicles_route = router.get(
            "https://fleet-api.prd.eu.vn.cloud.tesla.com/api/1/vehicles"
        ).mock(
            side_effect=[
                httpx.Response(401, json={"error": "token expired"}),
                httpx.Response(200, json={"response": [{"vin": "LRW3E7EK1PC000002"}]}),
            ]
        )

        refresh_route = router.post(
            "https://fleet-auth.prd.vn.cloud.tesla.com/oauth2/v3/token"
        ).mock(
            return_value=httpx.Response(
                200,
                json={
                    "access_token": "fresh-access-token",
                    "refresh_token": "rotated-refresh-token",
                    "expires_in": 28800,
                },
            )
        )

        client = TeslaFleetClient(cfg)
        try:
            result = await client.list_vehicles()
            assert result["response"][0]["vin"] == "LRW3E7EK1PC000002"
        finally:
            await client.aclose()

        assert vehicles_route.call_count == 2
        assert refresh_route.call_count == 1
        assert vehicles_route.calls[1].request.headers["Authorization"] == "Bearer fresh-access-token"

        persisted = json.loads(token_file.read_text(encoding="utf-8"))
        assert persisted["access_token"] == "fresh-access-token"
        assert persisted["refresh_token"] == "rotated-refresh-token"


@pytest.mark.asyncio
async def test_helpful_error_hints_for_asleep_and_unsigned_commands(tmp_path: Path) -> None:
    cfg = Settings(
        _env_file=None,
        mcp_auth_tokens="tok",
        tesla_access_token="valid-token",
        tesla_default_vin="5YJ3E1EA7KF000001",
        tesla_token_store_path=str(tmp_path / "tokens.json"),
    )

    with respx.mock() as router:
        router.get(
            "https://fleet-api.prd.na.vn.cloud.tesla.com/api/1/vehicles/5YJ3E1EA7KF000001/vehicle_data"
        ).mock(return_value=httpx.Response(408, json={"error": "vehicle unavailable: asleep"}))

        router.post(
            "https://fleet-api.prd.na.vn.cloud.tesla.com/api/1/vehicles/5YJ3E1EA7KF000001/command/door_unlock"
        ).mock(
            return_value=httpx.Response(
                403,
                json={"error": "Vehicle rejected request: signed command required by vehicle protocol"},
            )
        )

        client = TeslaFleetClient(cfg)
        try:
            with pytest.raises(TeslaAPIError) as exc_asleep:
                await client.get_vehicle_data()
            assert exc_asleep.value.status_code == 408
            assert "wake_up" in (exc_asleep.value.hint or "")

            with pytest.raises(TeslaAPIError) as exc_unsigned:
                await client.send_command("door_unlock")
            assert exc_unsigned.value.status_code == 403
            assert "docker-compose.proxy.yml" in (exc_unsigned.value.hint or "")
        finally:
            await client.aclose()


def test_vin_and_command_validation_rejects_traversal(tmp_path: Path) -> None:
    cfg = Settings(
        _env_file=None,
        mcp_auth_tokens="tok",
        tesla_access_token="valid-token",
        tesla_token_store_path=str(tmp_path / "tokens.json"),
    )
    client = TeslaFleetClient(cfg)

    with pytest.raises(TeslaAPIError):
        client.resolve_vin("../admin")

    with pytest.raises(TeslaAPIError):
        client.resolve_vin(None)
