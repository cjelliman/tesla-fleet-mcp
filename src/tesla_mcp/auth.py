"""Bearer token & API key authentication ASGI middleware for the MCP server."""

from __future__ import annotations

import hmac
import json
import logging
from collections.abc import Iterable

from starlette.types import ASGIApp, Receive, Scope, Send

logger = logging.getLogger(__name__)


class TokenAuthenticator:
    """Constant-time token validator supporting multiple named tokens."""

    def __init__(self, tokens: dict[str, str]) -> None:
        self._tokens = {label: secret for label, secret in tokens.items() if secret}

    @property
    def is_configured(self) -> bool:
        return bool(self._tokens)

    @property
    def token_count(self) -> int:
        return len(self._tokens)

    def verify(self, candidate: str | None) -> str | None:
        """Validate candidate token using constant-time comparison.

        Returns the matched token's label on success, or None if invalid.
        """
        if not candidate or not self._tokens:
            return None

        matched_label: str | None = None
        for label, expected in self._tokens.items():
            # Compare against every entry without early return to avoid
            # leaking which token index matched via timing differences.
            if hmac.compare_digest(candidate.encode("utf-8"), expected.encode("utf-8")):
                matched_label = label
        return matched_label


def extract_token_from_headers(headers: Iterable[tuple[bytes, bytes]]) -> str | None:
    """Extract bearer token from Authorization header or X-API-Key header."""
    api_key: str | None = None
    for raw_name, raw_value in headers:
        name = raw_name.lower()
        if name == b"authorization":
            try:
                value = raw_value.decode("latin-1").strip()
            except UnicodeDecodeError:
                return None
            parts = value.split(None, 1)
            if len(parts) == 2 and parts[0].lower() == "bearer":
                token = parts[1].strip()
                return token or None
            # Present Authorization header with unsupported scheme -> do not fall back
            return None
        if name == b"x-api-key":
            try:
                api_key = raw_value.decode("latin-1").strip() or None
            except UnicodeDecodeError:
                api_key = None
    return api_key


class BearerTokenAuthMiddleware:
    """Pure ASGI middleware enforcing Bearer/API-Key token security.

    Using a pure ASGI middleware (rather than BaseHTTPMiddleware) avoids response
    buffering issues with MCP Streamable HTTP and SSE streaming responses.
    """

    def __init__(
        self,
        app: ASGIApp,
        authenticator: TokenAuthenticator,
        exempt_paths: set[str] | None = None,
        allow_insecure_no_auth: bool = False,
    ) -> None:
        if not authenticator.is_configured and not allow_insecure_no_auth:
            raise ValueError(
                "MCP_AUTH_TOKENS must be configured with at least one token. "
                "Generate one with: openssl rand -hex 32"
            )
        self.app = app
        self.authenticator = authenticator
        self.exempt_paths = exempt_paths or {"/health"}
        self.allow_insecure_no_auth = allow_insecure_no_auth

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        if path in self.exempt_paths:
            await self.app(scope, receive, send)
            return

        if not self.authenticator.is_configured and self.allow_insecure_no_auth:
            await self.app(scope, receive, send)
            return

        token = extract_token_from_headers(scope.get("headers", []))
        client_label = self.authenticator.verify(token)

        if client_label is None:
            client = scope.get("client")
            client_ip = client[0] if client else "unknown"
            logger.warning(
                "Rejected unauthorized MCP request to %s from %s",
                path,
                client_ip,
            )
            await self._send_unauthorized(send, missing=token is None)
            return

        # Attach authenticated label to ASGI scope state for downstream auditing
        scope.setdefault("state", {})["mcp_auth_client"] = client_label
        logger.debug("Authenticated MCP request to %s as '%s'", path, client_label)
        await self.app(scope, receive, send)

    @staticmethod
    async def _send_unauthorized(send: Send, *, missing: bool) -> None:
        detail = (
            "Missing authentication token. Provide 'Authorization: Bearer <token>' or 'X-API-Key: <token>'."
            if missing
            else "Invalid authentication token."
        )
        body = json.dumps({"error": "unauthorized", "detail": detail}).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode("ascii")),
                    (b"www-authenticate", b'Bearer realm="tesla-fleet-mcp"'),
                    (b"cache-control", b"no-store"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
