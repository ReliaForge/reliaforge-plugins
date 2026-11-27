"""Unified httpx.AsyncClient factory and concurrency-bounded wrapper."""

from __future__ import annotations

import asyncio
import contextlib
import ssl
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx


def _resolve_ssl_verify(
    *,
    verify_tls: bool,
    ca_bundle_path: str | Path | None,
) -> bool | ssl.SSLContext:
    if not verify_tls:
        return False
    if ca_bundle_path is None:
        return True
    bundle = Path(ca_bundle_path)
    if not bundle.is_file():
        raise ValueError(f"CA bundle file does not exist: {bundle}")
    return ssl.create_default_context(cafile=str(bundle))


def build_async_client(
    base_url: str,
    *,
    timeout_seconds: float = 10.0,
    verify_tls: bool = True,
    ca_bundle_path: str | Path | None = None,
    headers: Mapping[str, str] | None = None,
    follow_redirects: bool = False,
    limits: httpx.Limits | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> httpx.AsyncClient:
    """Create an httpx.AsyncClient with explicit timeouts, TLS validation, and bounds."""

    parsed = urlsplit(base_url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("base_url must be an http or https URL")
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be positive")

    verify = _resolve_ssl_verify(verify_tls=verify_tls, ca_bundle_path=ca_bundle_path)
    effective_limits = limits or httpx.Limits(max_connections=20, max_keepalive_connections=10)
    return httpx.AsyncClient(
        base_url=base_url.strip().rstrip("/"),
        timeout=httpx.Timeout(timeout_seconds),
        verify=verify,
        headers=dict(headers) if headers else None,
        follow_redirects=follow_redirects,
        limits=effective_limits,
        transport=transport,
    )


class BoundedClient:
    """Instance-owned AsyncClient wrapper enforcing an asyncio.Semaphore concurrency cap."""

    def __init__(self, client: httpx.AsyncClient, *, max_concurrency: int = 8) -> None:
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be at least 1")
        self._client = client
        self._max_concurrency = max_concurrency
        self._semaphore = asyncio.Semaphore(max_concurrency)

    @property
    def client(self) -> httpx.AsyncClient:
        return self._client

    @property
    def max_concurrency(self) -> int:
        return self._max_concurrency

    @contextlib.asynccontextmanager
    async def acquire(self) -> AsyncIterator[httpx.AsyncClient]:
        """Acquire a concurrency slot and yield the underlying AsyncClient."""

        async with self._semaphore:
            yield self._client

    async def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        """Send an HTTP request under the concurrency semaphore."""

        async with self._semaphore:
            return await self._client.request(method, url, **kwargs)

    async def get(self, url: str, **kwargs: Any) -> httpx.Response:
        return await self.request("GET", url, **kwargs)

    async def post(self, url: str, **kwargs: Any) -> httpx.Response:
        return await self.request("POST", url, **kwargs)

    async def put(self, url: str, **kwargs: Any) -> httpx.Response:
        return await self.request("PUT", url, **kwargs)

    async def patch(self, url: str, **kwargs: Any) -> httpx.Response:
        return await self.request("PATCH", url, **kwargs)

    async def delete(self, url: str, **kwargs: Any) -> httpx.Response:
        return await self.request("DELETE", url, **kwargs)

    @contextlib.asynccontextmanager
    async def stream(self, method: str, url: str, **kwargs: Any) -> AsyncIterator[httpx.Response]:
        """Open a streaming HTTP response while holding a concurrency slot."""

        async with self._semaphore, self._client.stream(method, url, **kwargs) as response:
            yield response

    async def aclose(self) -> None:
        """Close the wrapped httpx.AsyncClient."""

        await self._client.aclose()

    async def __aenter__(self) -> BoundedClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()
