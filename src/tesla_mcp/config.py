"""Configuration management for the Tesla Fleet MCP Server."""

from __future__ import annotations

from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

FLEET_API_URLS: dict[str, str] = {
    "na": "https://fleet-api.prd.na.vn.cloud.tesla.com",
    "eu": "https://fleet-api.prd.eu.vn.cloud.tesla.com",
    "cn": "https://fleet-api.prd.cn.vn.cloud.tesla.com",
}

AUTH_TOKEN_URLS: dict[str, str] = {
    "na": "https://fleet-auth.prd.vn.cloud.tesla.com/oauth2/v3/token",
    "eu": "https://fleet-auth.prd.vn.cloud.tesla.com/oauth2/v3/token",
    "cn": "https://auth.tesla.cn/oauth2/v3/token",
}


class Settings(BaseSettings):
    """Application settings loaded from environment variables or .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- MCP Server Security ---
    mcp_auth_tokens: str = Field(
        default="",
        description=(
            "Comma-separated bearer tokens for accessing the MCP server. "
            "Optionally prefix with a client label: 'clientA:token1,clientB:token2'."
        ),
    )
    allow_insecure_no_auth: bool = Field(
        default=False,
        description="Explicitly allow running without MCP token authentication (NOT recommended).",
    )

    # --- Server Binding ---
    host: str = Field(default="0.0.0.0", description="Host interface to bind.")
    port: int = Field(default=8080, ge=1, le=65535, description="HTTP port to listen on.")
    mcp_path: str = Field(default="/mcp", description="HTTP path for Streamable HTTP MCP endpoint.")
    mcp_stateless_http: bool = Field(
        default=False,
        description="Enable stateless Streamable HTTP mode (disables persistent MCP session IDs).",
    )
    mcp_allowed_hosts: str = Field(
        default="",
        description=(
            "Optional comma-separated allowed Host header patterns for DNS rebinding protection "
            "(e.g. 'localhost:*,127.0.0.1:*,tesla-mcp.example.com'). If empty, Host header "
            "filtering is disabled and access is controlled via Bearer token authentication."
        ),
    )
    mcp_allowed_origins: str = Field(
        default="",
        description="Optional comma-separated allowed Origin headers when MCP_ALLOWED_HOSTS is set.",
    )
    log_level: str = Field(default="INFO", description="Logging level (DEBUG, INFO, WARNING, ERROR).")

    # --- Tesla Fleet API ---
    tesla_region: Literal["na", "eu", "cn"] = Field(
        default="na",
        description="Tesla Fleet API region: 'na' (North America/APAC), 'eu' (EMEA), or 'cn' (China).",
    )
    tesla_base_url: str | None = Field(
        default=None,
        description="Optional override for the Tesla Fleet API base URL.",
    )
    tesla_command_proxy_url: str | None = Field(
        default=None,
        description=(
            "Optional URL of Tesla Vehicle Command HTTP Proxy (e.g. https://tesla-http-proxy:4443) "
            "used to cryptographically sign vehicle commands."
        ),
    )
    tesla_proxy_ca_bundle: str | None = Field(
        default=None,
        description="Optional path to CA or self-signed cert PEM to trust for tesla_command_proxy_url.",
    )
    tesla_proxy_verify_ssl: bool = Field(
        default=False,
        description="Verify TLS cert for tesla_command_proxy_url when no CA bundle is provided.",
    )

    # --- Tesla OAuth Credentials ---
    tesla_access_token: str | None = Field(
        default=None,
        description="Tesla Fleet API OAuth2 access token.",
    )
    tesla_refresh_token: str | None = Field(
        default=None,
        description="Tesla Fleet API OAuth2 refresh token for automatic token renewal.",
    )
    tesla_client_id: str | None = Field(
        default=None,
        description="Tesla Developer application Client ID (required for token refresh).",
    )
    tesla_client_secret: str | None = Field(
        default=None,
        description="Tesla Developer application Client Secret (optional for refresh).",
    )
    tesla_token_store_path: str = Field(
        default="/data/tokens.json",
        description="File path for persisting rotated Tesla OAuth tokens across restarts.",
    )
    tesla_default_vin: str | None = Field(
        default=None,
        description="Default vehicle VIN used when a tool call omits the vin argument.",
    )
    tesla_request_timeout: float = Field(
        default=30.0,
        ge=1.0,
        le=120.0,
        description="HTTP timeout in seconds for Tesla Fleet API requests.",
    )

    @property
    def resolved_fleet_base_url(self) -> str:
        """Return the configured or region-derived Tesla Fleet API base URL."""
        if self.tesla_base_url:
            return self.tesla_base_url.rstrip("/")
        return FLEET_API_URLS[self.tesla_region]

    @property
    def resolved_command_proxy_url(self) -> str | None:
        """Return the normalized Vehicle Command Proxy URL if configured."""
        if self.tesla_command_proxy_url:
            return self.tesla_command_proxy_url.rstrip("/")
        return None

    @property
    def resolved_auth_token_url(self) -> str:
        """Return the OAuth2 token refresh URL for the configured region."""
        return AUTH_TOKEN_URLS[self.tesla_region]

    def parsed_allowed_hosts(self) -> list[str]:
        return [h.strip() for h in self.mcp_allowed_hosts.split(",") if h.strip()]

    def parsed_allowed_origins(self) -> list[str]:
        return [o.strip() for o in self.mcp_allowed_origins.split(",") if o.strip()]

    def parsed_auth_tokens(self) -> dict[str, str]:
        """Parse MCP_AUTH_TOKENS into a mapping of {label: secret_token}.

        Supports both bare tokens ('secret1,secret2') and labeled tokens
        ('client1:secret1,client2:secret2').
        """
        tokens: dict[str, str] = {}
        if not self.mcp_auth_tokens or not self.mcp_auth_tokens.strip():
            return tokens

        for idx, raw_entry in enumerate(self.mcp_auth_tokens.split(","), start=1):
            entry = raw_entry.strip()
            if not entry:
                continue
            if ":" in entry:
                label, secret = entry.split(":", 1)
                label = label.strip() or f"token-{idx}"
                secret = secret.strip()
            else:
                label = f"token-{idx}"
                secret = entry

            if not secret:
                continue
            # Ensure unique labels if duplicates exist
            unique_label = label
            suffix = 2
            while unique_label in tokens:
                unique_label = f"{label}-{suffix}"
                suffix += 1
            tokens[unique_label] = secret

        return tokens
