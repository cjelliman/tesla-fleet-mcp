"""Tests for MCP server Bearer / API-Key token authentication."""

from __future__ import annotations

import httpx
import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from tesla_mcp.auth import BearerTokenAuthMiddleware, TokenAuthenticator
from tesla_mcp.config import Settings


def _make_dummy_app(tokens: dict[str, str], *, allow_insecure: bool = False):
    async def health(_request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok"})

    async def protected(request: Request) -> JSONResponse:
        return JSONResponse({"client": request.scope.get("state", {}).get("mcp_auth_client")})

    base = Starlette(
        routes=[
            Route("/health", health, methods=["GET"]),
            Route("/mcp", protected, methods=["POST", "GET"]),
        ]
    )
    return BearerTokenAuthMiddleware(
        base,
        authenticator=TokenAuthenticator(tokens),
        exempt_paths={"/health"},
        allow_insecure_no_auth=allow_insecure,
    )


def test_parse_auth_tokens_supports_plain_and_labeled() -> None:
    cfg = Settings(
        _env_file=None,
        mcp_auth_tokens="laptop:secret-1, plain-secret-2, phone:secret-3",
    )
    parsed = cfg.parsed_auth_tokens()
    assert parsed == {
        "laptop": "secret-1",
        "token-2": "plain-secret-2",
        "phone": "secret-3",
    }


def test_middleware_fails_closed_without_tokens() -> None:
    with pytest.raises(ValueError, match="MCP_AUTH_TOKENS"):
        _make_dummy_app({})


@pytest.mark.asyncio
async def test_health_is_exempt_and_mcp_requires_valid_token() -> None:
    app = _make_dummy_app({"laptop": "super-secret-1", "claude": "super-secret-2"})
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Health bypasses auth
        resp = await client.get("/health")
        assert resp.status_code == 200
        assert resp.json() == {"status": "ok"}

        # Missing token -> 401
        resp = await client.post("/mcp")
        assert resp.status_code == 401
        assert "Bearer" in resp.headers.get("www-authenticate", "")
        assert resp.json()["error"] == "unauthorized"

        # Wrong token -> 401
        resp = await client.post("/mcp", headers={"Authorization": "Bearer wrong-token"})
        assert resp.status_code == 401

        # Unsupported auth scheme -> 401 (does not fall back to X-API-Key)
        resp = await client.post(
            "/mcp",
            headers={"Authorization": "Basic dXNlcjpwYXNz", "X-API-Key": "super-secret-1"},
        )
        assert resp.status_code == 401

        # Valid Bearer token -> 200 with matched label
        resp = await client.post("/mcp", headers={"Authorization": "Bearer super-secret-2"})
        assert resp.status_code == 200
        assert resp.json() == {"client": "claude"}

        # Valid X-API-Key header -> 200 with matched label
        resp = await client.post("/mcp", headers={"X-API-Key": "super-secret-1"})
        assert resp.status_code == 200
        assert resp.json() == {"client": "laptop"}
