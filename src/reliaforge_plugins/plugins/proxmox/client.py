"""Async Proxmox VE REST API client built over BoundedClient."""

from __future__ import annotations

import ssl
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from reliaforge_plugins._shared.http import BoundedClient, build_async_client

from .settings import ProxmoxSettings


class ProxmoxError(RuntimeError):
    """Base domain error for Proxmox operations without leaking secrets."""


class ProxmoxNotConfiguredError(ProxmoxError):
    """Raised when an operation requires configured Proxmox credentials."""


class ProxmoxValidationError(ProxmoxError):
    """Raised when an input parameter fails validation."""


class ProxmoxUpstreamError(ProxmoxError):
    """Raised when the Proxmox API fails or returns an unexpected status."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 502,
        upstream_status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.upstream_status = upstream_status


def _build_ssl_context(
    *,
    verify_tls: bool,
    ca_bundle_path: Path | None,
) -> ssl.SSLContext | bool:
    if not verify_tls:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    if ca_bundle_path is not None:
        return ssl.create_default_context(cafile=str(ca_bundle_path))
    return ssl.create_default_context()


class ProxmoxClient:
    """Thin async client encapsulating PVEAPIToken authentication and /api2/json envelope."""

    def __init__(
        self,
        settings: ProxmoxSettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not settings.is_configured or settings.token_secret is None:
            raise ProxmoxNotConfiguredError("Proxmox plugin is not configured")
        self._settings = settings
        self._api_base_url = settings.api_base_url()
        token_value = settings.token_secret.get_secret_value().strip()
        self._auth_header = f"PVEAPIToken={settings.token_id.strip()}={token_value}"
        raw_client = build_async_client(
            self._api_base_url,
            timeout_seconds=settings.request_timeout_seconds,
            verify_tls=settings.verify_tls,
            ca_bundle_path=settings.ca_bundle_path,
            headers={
                "Authorization": self._auth_header,
                "Accept": "application/json",
            },
            transport=transport,
        )
        self._http = BoundedClient(raw_client, max_concurrency=settings.max_concurrency)

    @property
    def auth_header(self) -> str:
        return self._auth_header

    def ssl_context(self) -> ssl.SSLContext | bool:
        return _build_ssl_context(
            verify_tls=self._settings.verify_tls,
            ca_bundle_path=self._settings.ca_bundle_path,
        )

    def vnc_websocket_url(self, node: str, vmid: int, *, port: int | str, ticket: str) -> str:
        """Build wss://.../vncwebsocket URL with URL-encoded vncticket."""

        parsed = urlsplit(self._api_base_url)
        ws_scheme = "wss" if parsed.scheme == "https" else "ws"
        base_path = parsed.path.rstrip("/")
        encoded_ticket = quote(ticket, safe="")
        encoded_port = quote(str(port), safe="")
        return (
            f"{ws_scheme}://{parsed.netloc}{base_path}"
            f"/nodes/{quote(node, safe='')}/lxc/{vmid}/vncwebsocket"
            f"?port={encoded_port}&vncticket={encoded_ticket}"
        )

    async def get_envelope(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Send a GET request and return PVE's parsed {"data": ..., ...} envelope."""

        return await self._request_envelope("GET", path, params=params)

    async def get_data(self, path: str, *, params: dict[str, Any] | None = None) -> Any:
        """Send a GET request and unwrap PVE's {"data": ...} payload."""

        return await self._request_data("GET", path, params=params)

    async def post_data(
        self,
        path: str,
        *,
        data: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> Any:
        """Send a POST request and unwrap PVE's {"data": ...} payload."""

        return await self._request_data("POST", path, data=data, params=params)

    async def delete_data(self, path: str, *, params: dict[str, Any] | None = None) -> Any:
        """Send a DELETE request and unwrap PVE's {"data": ...} payload."""

        return await self._request_data("DELETE", path, params=params)

    @staticmethod
    def _parse_response_envelope(response: httpx.Response) -> dict[str, Any]:
        if response.status_code == 404:
            raise ProxmoxUpstreamError(
                "Proxmox resource not found",
                status_code=404,
                upstream_status=404,
            )
        if response.status_code == 401:
            raise ProxmoxUpstreamError(
                "Proxmox API rejected credentials",
                status_code=502,
                upstream_status=401,
            )
        if response.status_code == 403:
            raise ProxmoxUpstreamError(
                "Proxmox API permission denied",
                status_code=403,
                upstream_status=403,
            )
        if not 200 <= response.status_code < 300:
            raise ProxmoxUpstreamError(
                f"Proxmox API returned HTTP {response.status_code}",
                status_code=502,
                upstream_status=response.status_code,
            )
        if response.status_code == 204:
            return {"data": None}
        try:
            payload = response.json()
        except ValueError as exc:
            raise ProxmoxUpstreamError(
                "Proxmox API returned invalid JSON",
                status_code=502,
                upstream_status=response.status_code,
            ) from exc
        if not isinstance(payload, dict) or "data" not in payload:
            raise ProxmoxUpstreamError(
                "Proxmox API envelope missing data field",
                status_code=502,
                upstream_status=response.status_code,
            )
        return payload

    async def _request_envelope(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            response = await self._http.request(method, path, params=params, data=data)
        except httpx.TimeoutException as exc:
            raise ProxmoxUpstreamError("Proxmox API request timed out", status_code=504) from exc
        except httpx.HTTPError as exc:
            raise ProxmoxUpstreamError(
                f"Proxmox API request failed ({type(exc).__name__})",
                status_code=502,
            ) from exc
        return self._parse_response_envelope(response)

    async def _request_data(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
    ) -> Any:
        envelope = await self._request_envelope(method, path, params=params, data=data)
        return envelope["data"]

    async def aclose(self) -> None:
        """Close the underlying bounded httpx client."""

        await self._http.aclose()
