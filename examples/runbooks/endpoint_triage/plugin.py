"""Single-file schema-driven runbook plugin for HTTP, TLS, and TCP endpoint triage."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import ipaddress
import math
import ssl
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator
from reliaforge.plugins.contract import BasePlugin, HealthStatus, PluginHealth, PluginManifest
from reliaforge.runbooks import (
    RunbookContext,
    RunbookPreviewDetails,
    RunbookRegistry,
    create_runbook_router,
)

HttpProbeFn = Callable[[str, bool, int, float], Any]
TlsProbeFn = Callable[[str, int, float], Any]
TcpConnectFn = Callable[[str, int, float], Any]

_REDIRECT_STATUS_CODES = frozenset({301, 302, 303, 307, 308})
_SECURITY_HEADERS: tuple[str, ...] = (
    "strict-transport-security",
    "content-security-policy",
    "x-content-type-options",
    "x-frame-options",
    "referrer-policy",
)


def _elapsed_ms(start: float) -> float:
    return round(max(0.0, (time.perf_counter() - start) * 1000.0), 2)


def _validate_host_literal(value: str) -> str:
    cleaned = value.strip()
    if not cleaned or any(ch.isspace() for ch in cleaned) or "/" in cleaned:
        raise ValueError("host must be a hostname or IP literal without scheme or slash")
    try:
        return str(ipaddress.ip_address(cleaned))
    except ValueError:
        if ":" in cleaned:
            raise ValueError("host must not include a port number") from None
        return cleaned.rstrip(".").lower()


class HttpProbeParams(BaseModel):
    """Parameters for HTTP reachability, redirect chain, and security header probing."""

    model_config = ConfigDict(extra="forbid")

    url: str = Field(
        min_length=1,
        max_length=1024,
        title="Target URL",
        description="HTTP or HTTPS endpoint URL to probe.",
        json_schema_extra={
            "title_zh": "目标 URL",
            "description_zh": "要执行探测的 HTTP 或 HTTPS 端点地址。",
            "placeholder": "https://api.example.com/healthz",
            "placeholder_zh": "https://api.example.com/healthz",
        },
    )
    expected_status: int = Field(
        default=200,
        ge=100,
        le=599,
        title="Expected Status Code",
        description="Expected final HTTP response status code.",
        json_schema_extra={
            "title_zh": "预期状态码",
            "description_zh": "期望获得的最终 HTTP 响应状态码。",
        },
    )
    follow_redirects: bool = Field(
        default=True,
        title="Follow Redirects",
        description="Follow HTTP 3xx redirects up to max_redirects and record each hop.",
        json_schema_extra={
            "title_zh": "跟随重定向",
            "description_zh": "是否跟随 HTTP 3xx 重定向并逐跳记录重定向链路。",
        },
    )
    max_redirects: int = Field(
        default=5,
        ge=0,
        le=20,
        title="Max Redirects",
        description="Maximum number of redirect hops to follow when follow_redirects is enabled.",
        json_schema_extra={
            "title_zh": "最大重定向次数",
            "description_zh": "启用跟随重定向时允许追踪的最大跳转次数。",
        },
    )
    timeout_seconds: float = Field(
        default=5.0,
        gt=0.0,
        le=30.0,
        title="Timeout (seconds)",
        description="Per-hop HTTP request timeout in seconds.",
        json_schema_extra={
            "title_zh": "超时时间 (秒)",
            "description_zh": "单跳 HTTP 请求的超时时间 (秒)。",
        },
    )

    @field_validator("url")
    @classmethod
    def validate_http_url(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned or any(ch.isspace() for ch in cleaned):
            raise ValueError("url must not be blank or contain whitespace")
        parsed = urlsplit(cleaned)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.fragment
        ):
            raise ValueError("url must be a valid http or https URL without credentials")
        return cleaned


class TlsInspectParams(BaseModel):
    """Parameters for live TLS handshake and certificate inspection."""

    model_config = ConfigDict(extra="forbid")

    host: str = Field(
        min_length=1,
        max_length=253,
        title="Host",
        description="TLS server hostname or IP address to inspect.",
        json_schema_extra={
            "title_zh": "主机地址",
            "description_zh": "要检查 TLS 证书的服务主机名或 IP 地址。",
            "placeholder": "api.example.com",
            "placeholder_zh": "api.example.com",
        },
    )
    port: int = Field(
        default=443,
        ge=1,
        le=65535,
        title="Port",
        description="TCP port serving TLS.",
        json_schema_extra={
            "title_zh": "端口",
            "description_zh": "提供 TLS 服务的 TCP 端口号。",
        },
    )
    warn_days: int = Field(
        default=21,
        ge=1,
        le=365,
        title="Expiry Warning Days",
        description=(
            "Raise an expiry warning when remaining certificate days are within this threshold."
        ),
        json_schema_extra={
            "title_zh": "到期预警天数",
            "description_zh": "证书剩余有效天数小于或等于该阈值时触发即将到期预警。",
        },
    )
    timeout_seconds: float = Field(
        default=5.0,
        gt=0.0,
        le=30.0,
        title="Timeout (seconds)",
        description="TLS handshake timeout in seconds.",
        json_schema_extra={
            "title_zh": "超时时间 (秒)",
            "description_zh": "TLS 握手的超时时间 (秒)。",
        },
    )

    @field_validator("host")
    @classmethod
    def validate_host(cls, value: str) -> str:
        return _validate_host_literal(value)


class TcpLatencyParams(BaseModel):
    """Parameters for repeated async TCP connect RTT latency probing."""

    model_config = ConfigDict(extra="forbid")

    host: str = Field(
        min_length=1,
        max_length=253,
        title="Host",
        description="Target hostname or IP address for TCP connection probes.",
        json_schema_extra={
            "title_zh": "目标主机",
            "description_zh": "要探测 TCP 建连延迟的主机名或 IP 地址。",
            "placeholder": "api.example.com",
            "placeholder_zh": "api.example.com",
        },
    )
    port: int = Field(
        default=443,
        ge=1,
        le=65535,
        title="Port",
        description="Target TCP port number.",
        json_schema_extra={
            "title_zh": "端口",
            "description_zh": "目标 TCP 端口号。",
        },
    )
    attempts: int = Field(
        default=4,
        ge=1,
        le=20,
        title="Attempts",
        description="Number of sequential TCP connection attempts to measure.",
        json_schema_extra={
            "title_zh": "探测次数",
            "description_zh": "连续执行 TCP 建连探测的尝试次数。",
        },
    )
    timeout_seconds: float = Field(
        default=3.0,
        gt=0.0,
        le=30.0,
        title="Timeout (seconds)",
        description="Per-attempt TCP connection timeout in seconds.",
        json_schema_extra={
            "title_zh": "单次超时 (秒)",
            "description_zh": "单次 TCP 建连尝试的超时时间 (秒)。",
        },
    )

    @field_validator("host")
    @classmethod
    def validate_host(cls, value: str) -> str:
        return _validate_host_literal(value)


def _preview_http_probe(params: HttpProbeParams) -> RunbookPreviewDetails:
    return RunbookPreviewDetails(
        target=params.url,
        summary=(
            f"Probe HTTP endpoint {params.url} "
            f"(expected={params.expected_status}, follow_redirects={params.follow_redirects})"
        ),
    )


def _preview_tls_inspect(params: TlsInspectParams) -> RunbookPreviewDetails:
    target = f"{params.host}:{params.port}"
    return RunbookPreviewDetails(
        target=target,
        summary=f"Inspect TLS handshake and certificate on {target} (warn_days={params.warn_days})",
    )


def _preview_tcp_latency(params: TcpLatencyParams) -> RunbookPreviewDetails:
    target = f"{params.host}:{params.port}"
    return RunbookPreviewDetails(
        target=target,
        summary=f"Measure TCP connect RTT on {target} ({params.attempts} attempts)",
    )


def _extract_rdn_fields(rdn_sequence: object) -> dict[str, str]:
    fields: dict[str, str] = {}
    if not isinstance(rdn_sequence, (tuple, list)):
        return fields
    for rdn in rdn_sequence:
        if not isinstance(rdn, (tuple, list)):
            continue
        for pair in rdn:
            if isinstance(pair, (tuple, list)) and len(pair) == 2:
                fields[str(pair[0])] = str(pair[1])
    return fields


def _format_rdn(rdn_sequence: object) -> str:
    if not isinstance(rdn_sequence, (tuple, list)):
        return ""
    parts: list[str] = []
    for rdn in rdn_sequence:
        if not isinstance(rdn, (tuple, list)):
            continue
        for pair in rdn:
            if isinstance(pair, (tuple, list)) and len(pair) == 2:
                parts.append(f"{pair[0]}={pair[1]}")
    return ", ".join(parts)


def _format_subject_cn(rdn_sequence: object) -> str:
    fields = _extract_rdn_fields(rdn_sequence)
    if "commonName" in fields:
        return fields["commonName"]
    return _format_rdn(rdn_sequence)


def _format_ca_issuer(rdn_sequence: object) -> str:
    fields = _extract_rdn_fields(rdn_sequence)
    org = fields.get("organizationName", "").strip()
    cn = fields.get("commonName", "").strip()
    if org and cn and org != cn:
        return f"{org} ({cn})"
    if cn or org:
        return cn or org
    return _format_rdn(rdn_sequence)


def _extract_san_dns_names(raw_sans: object) -> list[str]:
    if not isinstance(raw_sans, (tuple, list)):
        return []
    dns_names: list[str] = []
    fallback_names: list[str] = []
    for item in raw_sans:
        if isinstance(item, (tuple, list)) and len(item) == 2:
            kind = str(item[0]).strip().upper()
            val = str(item[1]).strip()
            if kind == "DNS" and val:
                dns_names.append(val)
            elif val:
                fallback_names.append(val)
    return dns_names if dns_names else fallback_names


def _parse_not_after(raw_value: object) -> datetime | None:
    if not isinstance(raw_value, str) or not raw_value.strip():
        return None
    text = raw_value.strip()
    try:
        epoch = ssl.cert_time_to_seconds(text)
        return datetime.fromtimestamp(epoch, tz=UTC)
    except ValueError:
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _audit_security_headers(
    headers: Mapping[str, str],
) -> tuple[dict[str, str | None], list[str], list[str]]:
    lowered = {str(k).lower(): str(v) for k, v in headers.items()}
    audited: dict[str, str | None] = {}
    missing: list[str] = []
    warnings: list[str] = []
    for header_name in _SECURITY_HEADERS:
        val = lowered.get(header_name)
        cleaned = val.strip() if isinstance(val, str) and val.strip() else None
        audited[header_name] = cleaned
        if cleaned is None:
            missing.append(header_name)
            warnings.append(f"Missing security header: {header_name}")
    return audited, missing, warnings


async def _default_http_probe(
    url: str,
    follow_redirects: bool,
    max_redirects: int,
    timeout_seconds: float,
) -> dict[str, Any]:
    total_start = time.perf_counter()
    hops: list[dict[str, Any]] = []
    current_url = url
    last_response: httpx.Response | None = None
    error: str | None = None

    try:
        async with httpx.AsyncClient(
            timeout=timeout_seconds,
            follow_redirects=False,
        ) as client:
            max_hops = (max_redirects + 1) if follow_redirects else 1
            for _ in range(max_hops):
                hop_start = time.perf_counter()
                response = await client.get(current_url)
                hop_latency = _elapsed_ms(hop_start)
                location = response.headers.get("location")
                hops.append(
                    {
                        "url": current_url,
                        "status_code": response.status_code,
                        "location": location,
                        "latency_ms": hop_latency,
                    }
                )
                last_response = response
                if not follow_redirects or response.status_code not in _REDIRECT_STATUS_CODES:
                    break
                if not location:
                    break
                next_url = urljoin(current_url, location)
                if urlsplit(next_url).scheme not in {"http", "https"}:
                    error = "UnsupportedRedirectScheme"
                    break
                current_url = next_url
            else:
                if (
                    follow_redirects
                    and last_response is not None
                    and last_response.status_code in _REDIRECT_STATUS_CODES
                    and last_response.headers.get("location")
                ):
                    error = f"Exceeded max_redirects ({max_redirects})"
    except httpx.HTTPError as exc:
        error = type(exc).__name__

    total_latency_ms = _elapsed_ms(total_start)
    if last_response is None:
        return {
            "reachable": False,
            "final_url": current_url,
            "status_code": None,
            "latency_ms": total_latency_ms,
            "http_version": None,
            "redirect_chain": hops,
            "headers": {},
            "error": error or "HTTPError",
        }

    return {
        "reachable": error is None,
        "final_url": current_url,
        "status_code": last_response.status_code,
        "latency_ms": total_latency_ms,
        "http_version": last_response.http_version,
        "redirect_chain": hops,
        "headers": dict(last_response.headers),
        "error": error,
    }


async def _default_tls_probe(host: str, port: int, timeout_seconds: float) -> dict[str, Any]:
    context = ssl.create_default_context()
    try:
        _, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port, ssl=context, server_hostname=host),
            timeout=timeout_seconds,
        )
    except ssl.SSLCertVerificationError as exc:
        msg = str(exc)
        status = "expired" if "expired" in msg.lower() else "error"
        return {
            "status": status,
            "protocol": None,
            "cipher": None,
            "subject_cn": host,
            "issuer": "",
            "san_dns_names": [],
            "not_after": None,
            "days_remaining": 0 if status == "expired" else None,
            "error": getattr(exc, "verify_message", None) or msg or type(exc).__name__,
        }
    except (OSError, TimeoutError, ssl.SSLError) as exc:
        return {
            "status": "error",
            "protocol": None,
            "cipher": None,
            "subject_cn": host,
            "issuer": "",
            "san_dns_names": [],
            "not_after": None,
            "days_remaining": None,
            "error": type(exc).__name__,
        }

    try:
        ssl_obj: Any = writer.get_extra_info("ssl_object")
        cert = ssl_obj.getpeercert() if ssl_obj is not None else {}
        protocol = ssl_obj.version() if ssl_obj is not None else None
        cipher_info = ssl_obj.cipher() if ssl_obj is not None else None
        cipher = str(cipher_info[0]) if isinstance(cipher_info, tuple) and cipher_info else None
    finally:
        writer.close()
        with contextlib.suppress(OSError, TimeoutError):
            await asyncio.wait_for(writer.wait_closed(), timeout=1.0)

    if not isinstance(cert, Mapping):
        cert = {}
    not_after_dt = _parse_not_after(cert.get("notAfter"))
    days_remaining = (
        math.ceil((not_after_dt - datetime.now(UTC)).total_seconds() / 86400.0)
        if not_after_dt is not None
        else None
    )
    return {
        "protocol": protocol,
        "cipher": cipher,
        "subject_cn": _format_subject_cn(cert.get("subject")),
        "issuer": _format_ca_issuer(cert.get("issuer")),
        "san_dns_names": _extract_san_dns_names(cert.get("subjectAltName")),
        "not_after": not_after_dt.isoformat().replace("+00:00", "Z") if not_after_dt else None,
        "days_remaining": days_remaining,
        "error": None,
    }


async def _default_tcp_connect(host: str, port: int, timeout_seconds: float) -> float:
    start = time.perf_counter()
    _, writer = await asyncio.wait_for(
        asyncio.open_connection(host, port),
        timeout=timeout_seconds,
    )
    latency_ms = _elapsed_ms(start)
    writer.close()
    with contextlib.suppress(OSError, TimeoutError):
        await asyncio.wait_for(writer.wait_closed(), timeout=1.0)
    return latency_ms


async def _invoke_callable(fn: Callable[..., Any], *args: object) -> Any:
    raw = fn(*args)
    if inspect.isawaitable(raw):
        return await raw
    return raw


def _classify_tls_status(days_remaining: int | None, warn_days: int) -> str:
    if days_remaining is None:
        return "unknown"
    if days_remaining <= 0:
        return "expired"
    if days_remaining <= warn_days:
        return "expiring_soon"
    return "healthy"


def _evaluate_http_probe(
    params: HttpProbeParams,
    probe: Mapping[str, Any],
    ctx: RunbookContext,
) -> dict[str, object]:
    reachable = bool(probe.get("reachable", probe.get("status_code") is not None))
    status_code = probe.get("status_code")
    latency_ms = probe.get("latency_ms")
    error = probe.get("error")
    raw_hops = probe.get("redirect_chain")
    hops = list(raw_hops) if isinstance(raw_hops, list) else []
    if not hops and status_code is not None:
        hops = [
            {
                "url": params.url,
                "status_code": status_code,
                "location": probe.get("redirect_location"),
                "latency_ms": latency_ms,
            }
        ]
    final_url = str(probe.get("final_url") or (hops[-1]["url"] if hops else params.url))
    raw_headers = probe.get("headers")
    header_map = raw_headers if isinstance(raw_headers, Mapping) else {}
    sec_headers, missing_headers, sec_warnings = _audit_security_headers(header_map)

    matched = bool(reachable and status_code == params.expected_status)
    if not reachable:
        status = "unreachable"
        summary = f"HTTP probe failed for {params.url} ({error or 'unreachable'})"
        ctx.log(summary, level="ERROR")
    elif matched:
        status = "healthy"
        summary = (
            f"HTTP {status_code} matched expected {params.expected_status} "
            f"({len(hops)} hop(s), {latency_ms} ms)"
        )
        ctx.log(summary)
    else:
        status = "mismatch"
        summary = f"HTTP {status_code} did not match expected {params.expected_status}"
        ctx.log(summary, level="WARNING")

    if reachable and missing_headers:
        ctx.log(
            f"Missing security headers on {final_url}: {', '.join(missing_headers)}",
            level="WARNING",
        )

    return {
        "url": params.url,
        "final_url": final_url,
        "reachable": reachable,
        "status_code": status_code,
        "expected_status": params.expected_status,
        "matched_expected": matched,
        "latency_ms": latency_ms,
        "http_version": probe.get("http_version"),
        "follow_redirects": params.follow_redirects,
        "redirect_count": max(0, len(hops) - 1),
        "redirect_chain": hops,
        "security_headers": sec_headers,
        "missing_security_headers": missing_headers,
        "security_warnings": sec_warnings,
        "error": error,
        "status": status,
        "summary": summary,
    }


def _evaluate_tls_probe(
    params: TlsInspectParams,
    probe: Mapping[str, Any],
    ctx: RunbookContext,
) -> dict[str, object]:
    raw_days = probe.get("days_remaining")
    days_remaining = int(raw_days) if isinstance(raw_days, int | float) else None
    not_after_raw = probe.get("not_after")
    if days_remaining is None and not_after_raw is not None:
        parsed_dt = _parse_not_after(not_after_raw)
        if parsed_dt is not None:
            days_remaining = math.ceil((parsed_dt - datetime.now(UTC)).total_seconds() / 86400.0)

    error = probe.get("error")
    explicit_status = probe.get("status")
    if error and explicit_status in {"expired", "error"}:
        tls_status = str(explicit_status)
    else:
        tls_status = _classify_tls_status(days_remaining, params.warn_days)

    expiry_warning = bool(
        tls_status in {"expiring_soon", "expired", "error", "unknown"}
        or (days_remaining is not None and days_remaining <= params.warn_days)
    )
    san_raw = probe.get("san_dns_names")
    if san_raw is None:
        san_raw = probe.get("sans")
    san_dns_names = [str(item) for item in (san_raw or [])]
    subject_cn = str(probe.get("subject_cn") or probe.get("subject") or "")
    issuer = str(probe.get("issuer") or "")
    protocol = probe.get("protocol")
    cipher = probe.get("cipher")

    ctx.log(
        f"TLS {params.host}:{params.port} protocol={protocol} cipher={cipher} "
        f"issuer='{issuer}' days_remaining={days_remaining}",
        level="WARNING" if expiry_warning else "INFO",
    )
    summary = (
        f"TLS {params.host}:{params.port} status={tls_status} "
        f"(protocol={protocol}, days_remaining={days_remaining})"
    )
    return {
        "host": params.host,
        "port": params.port,
        "status": tls_status,
        "protocol": protocol,
        "cipher": cipher,
        "subject_cn": subject_cn,
        "issuer": issuer,
        "san_dns_names": san_dns_names,
        "not_after": not_after_raw,
        "days_remaining": days_remaining,
        "warn_days": params.warn_days,
        "expiry_warning": expiry_warning,
        "error": error,
        "summary": summary,
    }


def _compute_p95(sorted_samples: list[float]) -> float | None:
    if not sorted_samples:
        return None
    idx = max(0, math.ceil(0.95 * len(sorted_samples)) - 1)
    return round(sorted_samples[idx], 2)


def _summarize_tcp_latency(
    params: TcpLatencyParams,
    samples: list[float],
    errors: list[str],
    ctx: RunbookContext,
) -> dict[str, object]:
    succeeded = len(samples)
    failed = len(errors)
    success_rate_pct = round((succeeded / params.attempts) * 100.0, 2)
    sorted_samples = sorted(samples)
    min_ms = round(sorted_samples[0], 2) if sorted_samples else None
    avg_ms = round(sum(sorted_samples) / succeeded, 2) if sorted_samples else None
    p95_ms = _compute_p95(sorted_samples)
    max_ms = round(sorted_samples[-1], 2) if sorted_samples else None

    if succeeded == 0:
        status = "unreachable"
        summary = f"TCP {params.host}:{params.port} unreachable (0/{params.attempts} succeeded)"
    elif failed > 0:
        status = "degraded"
        summary = (
            f"TCP {params.host}:{params.port} degraded "
            f"({succeeded}/{params.attempts} succeeded, avg={avg_ms} ms)"
        )
    else:
        status = "healthy"
        summary = (
            f"TCP {params.host}:{params.port} healthy "
            f"(min={min_ms} avg={avg_ms} p95={p95_ms} max={max_ms} ms)"
        )
    ctx.log(summary, level="INFO" if status == "healthy" else "WARNING")
    return {
        "host": params.host,
        "port": params.port,
        "attempts": params.attempts,
        "succeeded": succeeded,
        "failed": failed,
        "success_rate_pct": success_rate_pct,
        "min_ms": min_ms,
        "avg_ms": avg_ms,
        "p95_ms": p95_ms,
        "max_ms": max_ms,
        "samples_ms": samples,
        "errors": errors,
        "status": status,
        "summary": summary,
    }


class Plugin(BasePlugin):
    """Single-file schema-driven runbook plugin for endpoint triage."""

    def __init__(self, manifest: PluginManifest) -> None:
        super().__init__(manifest)
        self._running = False
        self.http_probe_fn: HttpProbeFn = _default_http_probe
        self.tls_probe_fn: TlsProbeFn = _default_tls_probe
        self.tcp_connect_fn: TcpConnectFn = _default_tcp_connect
        self.registry = self._build_registry()
        self.router = create_runbook_router(self, self.registry)

    def _build_registry(self) -> RunbookRegistry:
        registry = RunbookRegistry(
            title="Endpoint Triage",
            title_zh="端点排障",
            description=(
                "Probe HTTP redirect chains and security headers, inspect TLS certificates, "
                "and measure TCP connect latency."
            ),
            description_zh=(
                "探测 HTTP 重定向链与安全响应头、检查 TLS 证书及协商参数, 并测量 TCP 建连延迟。"
            ),
        )
        self._register_http_probe(registry)
        self._register_tls_inspect(registry)
        self._register_tcp_latency(registry)
        return registry

    def _register_http_probe(self, registry: RunbookRegistry) -> None:
        @registry.action(
            "endpoint.http_probe",
            "HTTP Probe & Security Audit",
            title_zh="HTTP 探测与安全头审计",
            description=(
                "Probe HTTP reachability, trace redirect hops, verify status code, "
                "and audit response security headers."
            ),
            description_zh="探测 HTTP 端点可达性、逐跳追踪重定向链、核验状态码并审计安全响应头。",
            risk="safe",
            minimum_role="viewer",
            confirm=False,
            preview_builder=_preview_http_probe,
        )
        async def http_probe(
            params: HttpProbeParams,
            ctx: RunbookContext,
        ) -> dict[str, object]:
            ctx.log(
                f"Probing {params.url} (expected={params.expected_status}, "
                f"follow_redirects={params.follow_redirects}, max_redirects={params.max_redirects})"
            )
            raw = await _invoke_callable(
                self.http_probe_fn,
                params.url,
                params.follow_redirects,
                params.max_redirects,
                params.timeout_seconds,
            )
            if not isinstance(raw, Mapping):
                raise TypeError("http_probe_fn must return a mapping")
            return _evaluate_http_probe(params, raw, ctx)

    def _register_tls_inspect(self, registry: RunbookRegistry) -> None:
        @registry.action(
            "endpoint.tls_inspect",
            "Inspect TLS Certificate",
            title_zh="TLS 证书与协议检查",
            description=(
                "Perform a TLS handshake to inspect negotiated protocol, cipher suite, "
                "CA issuer, SAN DNS names, and expiry."
            ),
            description_zh=(
                "建立实时 TLS 握手以检查协商协议、加密套件、CA 签发机构、SAN 域名及到期时间。"
            ),
            risk="safe",
            minimum_role="viewer",
            confirm=False,
            preview_builder=_preview_tls_inspect,
        )
        async def tls_inspect(
            params: TlsInspectParams,
            ctx: RunbookContext,
        ) -> dict[str, object]:
            ctx.log(f"Connecting via TLS to {params.host}:{params.port}")
            raw = await _invoke_callable(
                self.tls_probe_fn,
                params.host,
                params.port,
                params.timeout_seconds,
            )
            if not isinstance(raw, Mapping):
                raise TypeError("tls_probe_fn must return a mapping")
            return _evaluate_tls_probe(params, raw, ctx)

    def _register_tcp_latency(self, registry: RunbookRegistry) -> None:
        @registry.action(
            "endpoint.tcp_latency",
            "TCP Connect Latency",
            title_zh="TCP 建连延迟探测",
            description=(
                "Measure repeated async TCP connect RTT latency (min, avg, p95, max) "
                "and connection success rate."
            ),
            description_zh="连续执行多次异步 TCP 建连探测, 统计最小/平均/P95/最大延迟与成功率。",
            risk="safe",
            minimum_role="operator",
            confirm=False,
            preview_builder=_preview_tcp_latency,
        )
        async def tcp_latency(
            params: TcpLatencyParams,
            ctx: RunbookContext,
        ) -> dict[str, object]:
            ctx.log(
                f"Probing TCP connect latency to {params.host}:{params.port} "
                f"(attempts={params.attempts}, timeout={params.timeout_seconds}s)"
            )
            samples: list[float] = []
            errors: list[str] = []
            for attempt in range(1, params.attempts + 1):
                start = time.perf_counter()
                try:
                    raw_ms = await _invoke_callable(
                        self.tcp_connect_fn,
                        params.host,
                        params.port,
                        params.timeout_seconds,
                    )
                except (OSError, TimeoutError) as exc:
                    err = f"attempt {attempt}: {type(exc).__name__}"
                    errors.append(err)
                    ctx.log(f"TCP attempt {attempt} failed: {type(exc).__name__}", level="WARNING")
                    continue
                rtt_ms = (
                    round(float(raw_ms), 2)
                    if isinstance(raw_ms, int | float)
                    else _elapsed_ms(start)
                )
                samples.append(rtt_ms)
                ctx.log(f"TCP attempt {attempt}: {rtt_ms} ms")
            return _summarize_tcp_latency(params, samples, errors, ctx)

    async def _on_initialize(self) -> None:
        if self.context is None:
            raise RuntimeError("plugin context is unavailable")

    async def _on_start(self) -> None:
        if self.context is None:
            raise RuntimeError("plugin context is unavailable")
        self._running = True

    async def _on_stop(self) -> None:
        self._running = False

    def _on_health_check(self) -> PluginHealth:
        return PluginHealth(
            status=HealthStatus.HEALTHY if self._running else HealthStatus.DEGRADED,
            details={"running": self._running},
        )
