"""Async Kubernetes APIServer HTTP client with dynamic SA token and CA reload."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator, Mapping
from typing import Any
from urllib.parse import urlsplit

import httpx

from reliaforge_plugins._shared.http import BoundedClient

from .auth import KubeAuthMaterial
from .settings import KubernetesSettings


class KubeError(RuntimeError):
    """Base domain error for Kubernetes operations without leaking secrets."""


class KubeNotConfiguredError(KubeError):
    """Raised when Kubernetes connectivity is not configured."""


class KubeValidationError(KubeError):
    """Raised when a user-supplied resource name, kind, or action is invalid."""


class KubePolicyError(PermissionError):
    """Raised when read_only or namespace allowlist policy rejects an operation."""


class KubeAuditUnavailableError(RuntimeError):
    """Raised when fail-closed audit persistence fails before upstream mutation."""


class KubeUpstreamError(KubeError):
    """Raised when the Kubernetes APIServer fails or returns an HTTP error."""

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


class KubernetesClient:
    """Bounded async httpx client with per-request token reload and CA rotation check."""

    def __init__(
        self,
        settings: KubernetesSettings,
        auth: KubeAuthMaterial,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._auth = auth
        self._transport = transport
        self._ca_fingerprint = auth.ca_fingerprint()
        self._http = self._create_bounded_client()
        self._retired_clients: list[BoundedClient] = []

    @property
    def auth(self) -> KubeAuthMaterial:
        return self._auth

    def _create_bounded_client(self) -> BoundedClient:
        verify = self._auth.build_ssl_context()
        raw_client = httpx.AsyncClient(
            base_url=self._auth.server_url,
            timeout=httpx.Timeout(self._settings.request_timeout_seconds),
            verify=verify,
            headers={"Accept": "application/json"},
            follow_redirects=False,
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
            transport=self._transport,
        )
        return BoundedClient(raw_client, max_concurrency=self._settings.max_concurrency)

    async def _ensure_current_client(self) -> BoundedClient:
        current_fp = self._auth.ca_fingerprint()
        if current_fp != self._ca_fingerprint:
            new_client = self._create_bounded_client()
            self._retired_clients.append(self._http)
            self._http = new_client
            self._ca_fingerprint = current_fp
        return self._http

    def _dynamic_headers(self, extra: Mapping[str, str] | None = None) -> dict[str, str]:
        headers: dict[str, str] = {}
        if extra:
            headers.update(extra)
        token = self._auth.read_bearer_token()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def exec_websocket_url(
        self,
        *,
        namespace: str,
        pod: str,
        container: str | None,
        shell: str,
    ) -> str:
        """Build the wss:// Kubernetes pod exec URL."""

        from urllib.parse import quote

        parsed = urlsplit(self._auth.server_url)
        ws_scheme = "wss" if parsed.scheme == "https" else "ws"
        base_path = parsed.path.rstrip("/")
        query_parts = [
            f"command={quote(shell, safe='')}",
            "stdin=true",
            "stdout=true",
            "stderr=false",
            "tty=true",
        ]
        if container:
            query_parts.insert(0, f"container={quote(container, safe='')}")
        return (
            f"{ws_scheme}://{parsed.netloc}{base_path}"
            f"/api/v1/namespaces/{quote(namespace, safe='')}/pods/{quote(pod, safe='')}/exec"
            f"?{'&'.join(query_parts)}"
        )

    def websocket_connect_kwargs(self, ws_url: str) -> dict[str, Any]:
        """Build headers and SSLContext with freshly read projected token and CA."""

        kwargs: dict[str, Any] = {
            "additional_headers": self._dynamic_headers(),
        }
        ssl_arg = self._auth.websocket_ssl(ws_url)
        if ssl_arg is not None:
            kwargs["ssl"] = ssl_arg
        return kwargs

    async def request_json(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json_body: Any = None,
        headers: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        """Send an authenticated JSON request to the Kubernetes APIServer."""

        client = await self._ensure_current_client()
        req_headers = self._dynamic_headers(headers)
        try:
            response = await client.request(
                method,
                path,
                params=params,
                json=json_body,
                headers=req_headers,
            )
        except httpx.TimeoutException as exc:
            raise KubeUpstreamError("Kubernetes API request timed out", status_code=504) from exc
        except httpx.HTTPError as exc:
            raise KubeUpstreamError(
                f"Kubernetes API request failed ({type(exc).__name__})",
                status_code=502,
            ) from exc

        self._raise_for_http_status(response)
        try:
            data = response.json()
        except ValueError as exc:
            raise KubeUpstreamError(
                "Kubernetes API returned invalid JSON",
                status_code=502,
            ) from exc
        if not isinstance(data, dict):
            raise KubeUpstreamError("Kubernetes API JSON root must be an object", status_code=502)
        return data

    async def get_text(
        self,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> str:
        """Send an authenticated plain-text GET request (e.g. pod logs)."""

        client = await self._ensure_current_client()
        req_headers = self._dynamic_headers({"Accept": "text/plain, */*", **(headers or {})})
        try:
            response = await client.get(path, params=params, headers=req_headers)
        except httpx.TimeoutException as exc:
            raise KubeUpstreamError("Kubernetes API request timed out", status_code=504) from exc
        except httpx.HTTPError as exc:
            raise KubeUpstreamError(
                f"Kubernetes API request failed ({type(exc).__name__})",
                status_code=502,
            ) from exc
        self._raise_for_http_status(response)
        return response.text

    @contextlib.asynccontextmanager
    async def stream_lines(
        self,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> AsyncIterator[httpx.Response]:
        """Open a streaming GET response with unbounded read timeout for SSE pod logs."""

        client = await self._ensure_current_client()
        req_headers = self._dynamic_headers({"Accept": "text/plain, */*", **(headers or {})})
        t = self._settings.request_timeout_seconds
        stream_timeout = httpx.Timeout(connect=t, read=None, write=t, pool=t)
        try:
            async with client.stream(
                "GET",
                path,
                params=params,
                headers=req_headers,
                timeout=stream_timeout,
            ) as response:
                self._raise_for_http_status(response)
                yield response
        except httpx.TimeoutException as exc:
            raise KubeUpstreamError("Kubernetes log stream timed out", status_code=504) from exc
        except httpx.HTTPError as exc:
            raise KubeUpstreamError(
                f"Kubernetes log stream failed ({type(exc).__name__})",
                status_code=502,
            ) from exc

    @staticmethod
    def _raise_for_http_status(response: httpx.Response) -> None:
        if 200 <= response.status_code < 300:
            return
        if response.status_code == 404:
            raise KubeUpstreamError(
                "Kubernetes resource not found",
                status_code=404,
                upstream_status=404,
            )
        if response.status_code in {401, 403}:
            raise KubeUpstreamError(
                "Kubernetes API rejected credentials or RBAC permissions",
                status_code=response.status_code if response.status_code == 403 else 502,
                upstream_status=response.status_code,
            )
        if response.status_code == 409:
            raise KubeUpstreamError(
                "Kubernetes resource conflict",
                status_code=409,
                upstream_status=409,
            )
        raise KubeUpstreamError(
            f"Kubernetes API returned HTTP {response.status_code}",
            status_code=502,
            upstream_status=response.status_code,
        )

    async def aclose(self) -> None:
        """Close active and retired HTTP clients and clean up transient mTLS files."""

        retired = list(self._retired_clients)
        self._retired_clients.clear()
        try:
            await self._http.aclose()
            for old_client in retired:
                with contextlib.suppress(Exception):
                    await old_client.aclose()
        finally:
            self._auth.close()
