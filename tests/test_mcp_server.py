"""End-to-end Streamable HTTP integration tests for the Tesla Fleet MCP Server."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx

from tesla_mcp.config import Settings
from tesla_mcp.server import create_app


def _parse_mcp_response(resp: httpx.Response) -> dict:
    """Parse either JSON or SSE-wrapped JSON-RPC response from Streamable HTTP."""
    content_type = resp.headers.get("content-type", "")
    if "text/event-stream" in content_type:
        for line in resp.text.splitlines():
            if line.startswith("data:"):
                payload = line[len("data:") :].strip()
                if payload:
                    return json.loads(payload)
        raise AssertionError(f"No JSON-RPC data line found in SSE response: {resp.text}")
    return resp.json()


@pytest.mark.asyncio
async def test_mcp_streamable_http_auth_and_tool_execution(tmp_path: Path) -> None:
    cfg = Settings(
        _env_file=None,
        mcp_auth_tokens="test-client:my-secret-mcp-token",
        mcp_stateless_http=True,
        tesla_region="na",
        tesla_access_token="tesla-access-token",
        tesla_default_vin="5YJ3E1EA7KF000001",
        tesla_token_store_path=str(tmp_path / "tokens.json"),
    )

    with respx.mock(assert_all_called=False) as router:
        router.get("https://fleet-api.prd.na.vn.cloud.tesla.com/api/1/vehicles").mock(
            return_value=httpx.Response(
                200,
                json={
                    "response": [
                        {
                            "id": 123456,
                            "vin": "5YJ3E1EA7KF000001",
                            "display_name": "Model 3",
                            "state": "online",
                        }
                    ]
                },
            )
        )
        router.post(
            "https://fleet-api.prd.na.vn.cloud.tesla.com/api/1/vehicles/5YJ3E1EA7KF000001/command/set_charge_limit"
        ).mock(return_value=httpx.Response(200, json={"response": {"result": True, "reason": ""}}))

        app = create_app(cfg)

        # Enter ASGI lifespan properly so FastMCP session_manager initializes
        async with _lifespan(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://mcp.test") as client:
                # 1. Health endpoint works without auth
                health = await client.get("/health")
                assert health.status_code == 200
                assert health.json()["auth_enabled"] is True

                # 2. MCP endpoint rejects missing token
                unauth = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
                assert unauth.status_code == 401

                headers = {
                    "Authorization": "Bearer my-secret-mcp-token",
                    "Accept": "application/json, text/event-stream",
                    "Content-Type": "application/json",
                }

                # 3. Initialize MCP handshake
                init_resp = await client.post(
                    "/mcp",
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-03-26",
                            "capabilities": {},
                            "clientInfo": {"name": "pytest", "version": "1.0"},
                        },
                    },
                )
                assert init_resp.status_code == 200
                init_body = _parse_mcp_response(init_resp)
                assert init_body["result"]["serverInfo"]["name"] == "tesla-fleet-mcp"

                # 4. List registered tools
                list_resp = await client.post(
                    "/mcp",
                    headers=headers,
                    json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                )
                assert list_resp.status_code == 200
                tools = _parse_mcp_response(list_resp)["result"]["tools"]
                tool_names = {t["name"] for t in tools}
                assert {"list_vehicles", "wake_up", "lock_doors", "set_charge_limit", "start_climate"} <= tool_names

                # 5. Call list_vehicles
                call_list = await client.post(
                    "/mcp",
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "tools/call",
                        "params": {"name": "list_vehicles", "arguments": {}},
                    },
                )
                assert call_list.status_code == 200
                call_list_body = _parse_mcp_response(call_list)
                text_out = call_list_body["result"]["content"][0]["text"]
                assert "Model 3" in text_out

                # 6. Call set_charge_limit
                call_charge = await client.post(
                    "/mcp",
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 4,
                        "method": "tools/call",
                        "params": {"name": "set_charge_limit", "arguments": {"percent": 80}},
                    },
                )
                assert call_charge.status_code == 200
                charge_out = json.loads(_parse_mcp_response(call_charge)["result"]["content"][0]["text"])
                assert charge_out["response"]["result"] is True


class _lifespan:
    """Minimal ASGI lifespan context manager for testing pure ASGI apps with httpx."""

    def __init__(self, app) -> None:
        self.app = app
        self._startup_done = None
        self._shutdown_trigger = None
        self._task = None

    async def __aenter__(self):
        import asyncio

        self._startup_done = asyncio.Event()
        self._shutdown_trigger = asyncio.Event()
        self._shutdown_done = asyncio.Event()

        async def receive():
            if not self._startup_done.is_set():
                return {"type": "lifespan.startup"}
            await self._shutdown_trigger.wait()
            return {"type": "lifespan.shutdown"}

        async def send(message):
            if message["type"] == "lifespan.startup.complete":
                self._startup_done.set()
            elif message["type"] == "lifespan.shutdown.complete":
                self._shutdown_done.set()

        self._task = asyncio.create_task(self.app({"type": "lifespan"}, receive, send))
        await self._startup_done.wait()
        return self

    async def __aexit__(self, exc_type, exc, tb):
        self._shutdown_trigger.set()
        await self._shutdown_done.wait()
        await self._task
