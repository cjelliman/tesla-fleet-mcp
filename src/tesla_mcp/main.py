"""CLI entrypoint for running the Tesla Fleet MCP Server."""

from __future__ import annotations

import logging
import sys

import uvicorn

from tesla_mcp.config import Settings
from tesla_mcp.server import create_app


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
        stream=sys.stdout,
    )


def run() -> None:
    """Start the HTTP/Streamable-HTTP Tesla Fleet MCP server."""
    settings = Settings()
    _configure_logging(settings.log_level)
    logger = logging.getLogger("tesla_mcp")

    tokens = settings.parsed_auth_tokens()
    if not tokens and not settings.allow_insecure_no_auth:
        logger.error(
            "Startup aborted: MCP_AUTH_TOKENS is not configured. "
            "Set MCP_AUTH_TOKENS in .env (e.g. openssl rand -hex 32)."
        )
        sys.exit(1)

    if not tokens and settings.allow_insecure_no_auth:
        logger.warning("Running WITHOUT MCP token authentication (ALLOW_INSECURE_NO_AUTH=true)!")
    else:
        logger.info("MCP token authentication enabled (%d configured token(s))", len(tokens))

    logger.info(
        "Starting Tesla Fleet MCP server on http://%s:%d%s (region=%s, command_proxy=%s)",
        settings.host,
        settings.port,
        settings.mcp_path,
        settings.tesla_region,
        "enabled" if settings.resolved_command_proxy_url else "disabled",
    )

    app = create_app(settings)
    uvicorn.run(
        app,
        host=settings.host,
        port=settings.port,
        log_level=settings.log_level.lower(),
    )


if __name__ == "__main__":
    run()
