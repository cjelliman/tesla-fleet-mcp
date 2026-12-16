"""Async Tesla Fleet API client with OAuth token rotation and Command Proxy routing."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from tesla_mcp.config import Settings

logger = logging.getLogger(__name__)

_VIN_OR_ID_RE = re.compile(r"^[A-Za-z0-9]{5,32}$")
_COMMAND_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")


class TeslaAPIError(Exception):
    """Structured error returned when a Tesla Fleet API request fails."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        hint: str | None = None,
        payload: Any = None,
    ) -> None:
        self.message = message
        self.status_code = status_code
        self.hint = hint
        self.payload = payload
        full = f"Tesla Fleet API error ({status_code}): {message}" if status_code else message
        if hint:
            full = f"{full}. Hint: {hint}"
        super().__init__(full)

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {"error": self.message}
        if self.status_code is not None:
            result["status_code"] = self.status_code
        if self.hint:
            result["hint"] = self.hint
        if self.payload is not None:
            result["details"] = self.payload
        return result


@dataclass
class OAuthTokens:
    """In-memory and persisted Tesla OAuth token bundle."""

    access_token: str | None = None
    refresh_token: str | None = None
    expires_at: float | None = None  # Unix timestamp

    def is_expiring(self, margin_seconds: float = 60.0) -> bool:
        if not self.access_token:
            return True
        if self.expires_at is None:
            return False
        return time.time() >= (self.expires_at - margin_seconds)


class TokenStore:
    """Atomic file-backed persistence for rotated Tesla OAuth tokens."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def load(self) -> OAuthTokens | None:
        if not self.path.exists():
            return None
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            return OAuthTokens(
                access_token=raw.get("access_token"),
                refresh_token=raw.get("refresh_token"),
                expires_at=raw.get("expires_at"),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to read token store %s: %s", self.path, exc)
            return None

    def save(self, tokens: OAuthTokens) -> None:
        payload = {
            "access_token": tokens.access_token,
            "refresh_token": tokens.refresh_token,
            "expires_at": tokens.expires_at,
            "updated_at": time.time(),
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self.path.with_suffix(f"{self.path.suffix}.tmp")
            tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
            os.replace(tmp_path, self.path)
        except OSError as exc:
            logger.warning(
                "Could not persist rotated Tesla tokens to %s (%s). "
                "Mount a writable volume at %s to preserve rotated refresh tokens.",
                self.path,
                exc,
                self.path.parent,
            )


class TeslaFleetClient:
    """Async HTTP client wrapping the Tesla Fleet API and optional Vehicle Command Proxy."""

    def __init__(
        self,
        settings: Settings,
        *,
        fleet_http_client: httpx.AsyncClient | None = None,
        proxy_http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings
        self._token_store = TokenStore(settings.tesla_token_store_path)
        self._refresh_lock = asyncio.Lock()
        self._tokens = self._init_tokens()

        self._owns_fleet_client = fleet_http_client is None
        self._fleet_client = fleet_http_client or httpx.AsyncClient(
            base_url=settings.resolved_fleet_base_url,
            timeout=settings.tesla_request_timeout,
            verify=True,
        )

        self._owns_proxy_client = False
        self._proxy_client: httpx.AsyncClient | None = proxy_http_client
        if self._proxy_client is None and settings.resolved_command_proxy_url:
            verify_setting: bool | str = (
                settings.tesla_proxy_ca_bundle
                if settings.tesla_proxy_ca_bundle
                else settings.tesla_proxy_verify_ssl
            )
            self._owns_proxy_client = True
            self._proxy_client = httpx.AsyncClient(
                base_url=settings.resolved_command_proxy_url,
                timeout=settings.tesla_request_timeout,
                verify=verify_setting,
            )

    def _init_tokens(self) -> OAuthTokens:
        stored = self._token_store.load()
        if stored and (stored.refresh_token or stored.access_token):
            logger.info("Loaded persisted Tesla OAuth tokens from %s", self._token_store.path)
            return OAuthTokens(
                access_token=stored.access_token or self.settings.tesla_access_token,
                refresh_token=stored.refresh_token or self.settings.tesla_refresh_token,
                expires_at=stored.expires_at,
            )
        return OAuthTokens(
            access_token=self.settings.tesla_access_token,
            refresh_token=self.settings.tesla_refresh_token,
        )

    async def aclose(self) -> None:
        if self._owns_fleet_client:
            await self._fleet_client.aclose()
        if self._owns_proxy_client and self._proxy_client is not None:
            await self._proxy_client.aclose()

    @property
    def has_command_proxy(self) -> bool:
        return self._proxy_client is not None

    def resolve_vin(self, vin: str | None) -> str:
        """Resolve and validate a vehicle VIN or numeric vehicle ID."""
        candidate = (vin or self.settings.tesla_default_vin or "").strip()
        if not candidate:
            raise TeslaAPIError(
                "No vehicle VIN provided and TESLA_DEFAULT_VIN is not set.",
                hint="Call list_vehicles first to discover your VIN, or set TESLA_DEFAULT_VIN.",
            )
        if not _VIN_OR_ID_RE.match(candidate):
            raise TeslaAPIError(
                f"Invalid vehicle identifier '{candidate}'.",
                hint="Provide a valid 17-character alphanumeric VIN or numeric vehicle ID.",
            )
        return candidate

    def _can_refresh(self) -> bool:
        return bool(self._tokens.refresh_token and self.settings.tesla_client_id)

    async def _ensure_access_token(self) -> str:
        if self._tokens.access_token and not self._tokens.is_expiring():
            return self._tokens.access_token

        if self._can_refresh():
            return await self._refresh_access_token(failed_token=self._tokens.access_token)

        if self._tokens.access_token:
            return self._tokens.access_token

        raise TeslaAPIError(
            "No Tesla OAuth access token configured.",
            hint=(
                "Set TESLA_ACCESS_TOKEN, or set TESLA_CLIENT_ID and TESLA_REFRESH_TOKEN "
                "in your environment."
            ),
        )

    async def _refresh_access_token(self, *, failed_token: str | None = None) -> str:
        """Refresh the Tesla OAuth2 access token with concurrency protection and persistence."""
        async with self._refresh_lock:
            # Another coroutine may have already refreshed the token while we waited for the lock
            if (
                self._tokens.access_token
                and self._tokens.access_token != failed_token
                and not self._tokens.is_expiring()
            ):
                return self._tokens.access_token

            if not self._can_refresh():
                raise TeslaAPIError(
                    "Cannot refresh Tesla OAuth token: TESLA_CLIENT_ID and TESLA_REFRESH_TOKEN are required.",
                    status_code=401,
                )

            form_data: dict[str, str] = {
                "grant_type": "refresh_token",
                "client_id": self.settings.tesla_client_id or "",
                "refresh_token": self._tokens.refresh_token or "",
            }
            if self.settings.tesla_client_secret:
                form_data["client_secret"] = self.settings.tesla_client_secret

            logger.info("Refreshing Tesla Fleet API OAuth access token")
            try:
                response = await self._fleet_client.post(
                    self.settings.resolved_auth_token_url,
                    data=form_data,
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                )
            except httpx.HTTPError as exc:
                raise TeslaAPIError(
                    f"Failed to contact Tesla OAuth endpoint: {exc}",
                    hint="Verify outbound HTTPS connectivity to Tesla auth servers.",
                ) from exc

            if response.status_code >= 400:
                body = _safe_json(response)
                raise TeslaAPIError(
                    "Tesla OAuth token refresh failed.",
                    status_code=response.status_code,
                    payload=body,
                    hint="Re-authorize your Tesla account and update TESLA_REFRESH_TOKEN.",
                )

            data = response.json()
            new_access = data.get("access_token")
            if not new_access:
                raise TeslaAPIError(
                    "Tesla OAuth token response did not include an access_token.",
                    payload=data,
                )

            # Tesla rotates refresh tokens on every refresh — always persist the new one
            new_refresh = data.get("refresh_token") or self._tokens.refresh_token
            expires_in = float(data.get("expires_in", 28800))
            self._tokens = OAuthTokens(
                access_token=new_access,
                refresh_token=new_refresh,
                expires_at=time.time() + expires_in,
            )
            self._token_store.save(self._tokens)
            logger.info("Successfully refreshed Tesla OAuth access token (expires in %.0fs)", expires_in)
            return new_access

    async def request(
        self,
        method: str,
        path: str,
        *,
        use_proxy: bool = False,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Execute an authenticated request against the Tesla Fleet API or Command Proxy."""
        client = self._proxy_client if (use_proxy and self._proxy_client is not None) else self._fleet_client
        token = await self._ensure_access_token()

        response = await self._send(
            client,
            method,
            path,
            token=token,
            params=params,
            json_body=json_body,
        )

        # Retry once on 401 if refresh credentials are configured
        if response.status_code == 401 and self._can_refresh():
            logger.info("Received 401 from Tesla Fleet API; refreshing token and retrying once")
            token = await self._refresh_access_token(failed_token=token)
            response = await self._send(
                client,
                method,
                path,
                token=token,
                params=params,
                json_body=json_body,
            )

        return self._handle_response(response, used_proxy=use_proxy and self._proxy_client is not None)

    async def _send(
        self,
        client: httpx.AsyncClient,
        method: str,
        path: str,
        *,
        token: str,
        params: dict[str, Any] | None,
        json_body: dict[str, Any] | None,
    ) -> httpx.Response:
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        }
        if json_body is not None:
            headers["Content-Type"] = "application/json"

        try:
            return await client.request(
                method=method,
                url=path,
                headers=headers,
                params=params,
                json=json_body,
            )
        except httpx.HTTPError as exc:
            target = "Tesla Vehicle Command Proxy" if client is self._proxy_client else "Tesla Fleet API"
            raise TeslaAPIError(
                f"HTTP error communicating with {target}: {exc}",
                hint=(
                    "Ensure the tesla-http-proxy container is running and reachable."
                    if client is self._proxy_client
                    else "Check network connectivity and TESLA_REGION / TESLA_BASE_URL."
                ),
            ) from exc

    def _handle_response(self, response: httpx.Response, *, used_proxy: bool) -> dict[str, Any]:
        payload = _safe_json(response)

        if response.status_code >= 400:
            err_msg = _extract_error_message(payload, response.text)
            hint = self._build_error_hint(response.status_code, err_msg, used_proxy=used_proxy)
            raise TeslaAPIError(
                err_msg,
                status_code=response.status_code,
                hint=hint,
                payload=payload,
            )

        if isinstance(payload, dict):
            return payload
        return {"response": payload}

    @staticmethod
    def _build_error_hint(status_code: int, message: str, *, used_proxy: bool) -> str | None:
        lower = message.lower()
        if status_code == 408 or "asleep" in lower or "offline" in lower:
            return "The vehicle appears to be asleep or offline. Call wake_up first and retry."
        if status_code == 401:
            return "Tesla access token is invalid or expired. Check TESLA_ACCESS_TOKEN or refresh credentials."
        if status_code == 403:
            if not used_proxy and ("signed" in lower or "protocol" in lower or "virtual key" in lower or "command" in lower):
                return (
                    "Modern Tesla vehicles require cryptographically signed commands via the "
                    "Tesla Vehicle Command Proxy. Start with docker-compose.proxy.yml and ensure "
                    "your virtual key is paired with the car."
                )
            return (
                "Access forbidden. Confirm your OAuth token includes the required scopes "
                "(vehicle_device_data, vehicle_cmds, vehicle_charging_cmds) and your virtual key is paired."
            )
        if status_code == 429:
            return "Tesla Fleet API rate limit reached. Pause briefly before retrying."
        return None

    # --- High-level Fleet API Methods ---

    async def list_vehicles(self, *, page: int | None = None, per_page: int | None = None) -> dict[str, Any]:
        params: dict[str, Any] = {}
        if page is not None:
            params["page"] = page
        if per_page is not None:
            params["per_page"] = per_page
        return await self.request("GET", "/api/1/vehicles", params=params or None)

    async def get_vehicle(self, vin: str | None = None) -> dict[str, Any]:
        resolved_vin = self.resolve_vin(vin)
        return await self.request("GET", f"/api/1/vehicles/{resolved_vin}")

    async def get_vehicle_data(
        self,
        vin: str | None = None,
        *,
        endpoints: list[str] | None = None,
    ) -> dict[str, Any]:
        resolved_vin = self.resolve_vin(vin)
        params = {"endpoints": ";".join(endpoints)} if endpoints else None
        return await self.request("GET", f"/api/1/vehicles/{resolved_vin}/vehicle_data", params=params)

    async def wake_up(
        self,
        vin: str | None = None,
        *,
        wait_until_online: bool = False,
        timeout_seconds: int = 45,
        poll_interval_seconds: float = 3.0,
    ) -> dict[str, Any]:
        resolved_vin = self.resolve_vin(vin)
        result = await self.request("POST", f"/api/1/vehicles/{resolved_vin}/wake_up", json_body={})
        if not wait_until_online:
            return result

        deadline = time.monotonic() + max(1, timeout_seconds)
        while True:
            state = (result.get("response") or {}).get("state")
            if state == "online":
                return result
            if time.monotonic() >= deadline:
                return {
                    **result,
                    "warning": f"Vehicle did not reach 'online' state within {timeout_seconds}s (last state: {state}).",
                }
            await asyncio.sleep(poll_interval_seconds)
            result = await self.request("POST", f"/api/1/vehicles/{resolved_vin}/wake_up", json_body={})

    async def get_fleet_status(self, vins: list[str]) -> dict[str, Any]:
        validated = [self.resolve_vin(v) for v in vins]
        return await self.request("POST", "/api/1/vehicles/fleet_status", json_body={"vins": validated})

    async def get_nearby_charging_sites(
        self,
        vin: str | None = None,
        *,
        count: int | None = None,
        radius: int | None = None,
        detail: bool | None = None,
    ) -> dict[str, Any]:
        resolved_vin = self.resolve_vin(vin)
        params: dict[str, Any] = {}
        if count is not None:
            params["count"] = count
        if radius is not None:
            params["radius"] = radius
        if detail is not None:
            params["detail"] = str(detail).lower()
        return await self.request(
            "GET",
            f"/api/1/vehicles/{resolved_vin}/nearby_charging_sites",
            params=params or None,
        )

    async def send_command(
        self,
        command: str,
        vin: str | None = None,
        *,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Send a vehicle command (automatically routed via Command Proxy when configured)."""
        if not _COMMAND_RE.match(command):
            raise TeslaAPIError(
                f"Invalid command name '{command}'.",
                hint="Command names must be lowercase letters, digits, and underscores (e.g. 'door_lock').",
            )
        resolved_vin = self.resolve_vin(vin)
        return await self.request(
            "POST",
            f"/api/1/vehicles/{resolved_vin}/command/{command}",
            use_proxy=True,
            json_body=payload if payload is not None else {},
        )


def _safe_json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return {"raw_body": response.text}


def _extract_error_message(payload: Any, fallback_text: str) -> str:
    if isinstance(payload, dict):
        for key in ("error", "error_description", "message"):
            val = payload.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
        resp = payload.get("response")
        if isinstance(resp, dict) and isinstance(resp.get("reason"), str):
            return resp["reason"]
    return fallback_text.strip() or "Unknown Tesla Fleet API error"
