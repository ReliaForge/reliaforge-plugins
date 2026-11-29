"""Docker Engine API integration, inventory normalization, logs, diff, and guarded actions."""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import quote

import httpx
from fastapi import status
from reliaforge.plugins.contract import HealthStatus, PluginHealth

from reliaforge_plugins._shared import http as shared_http
from reliaforge_plugins._shared.audit import AuditRecorderProtocol, AuditRecordInput
from reliaforge_plugins._shared.guards import _resolve_audit_recorder, require_audit_recorder
from reliaforge_plugins._shared.http import BoundedClient
from reliaforge_plugins._shared.intents import (
    IntentExpiredError,
    IntentMismatchError,
    IntentNotFoundError,
    IntentRejectedError,
    IntentStore,
    RiskLevel,
)
from reliaforge_plugins._shared.sse import format_sse_event

from .demux import DockerLogDemuxer, demux_docker_logs
from .diff import (
    ComposeDiffError,
    build_stack_diff,
    has_compose_file,
    redact_env_value,
    resolve_compose_file,
    validate_compose_project_name,
)
from .models import (
    DockerActionExecuteResponse,
    DockerActionPreviewRequest,
    DockerActionPreviewResponse,
    DockerActionType,
    DockerAttentionItem,
    DockerContainer,
    DockerContainerDetailResponse,
    DockerContainersResponse,
    DockerLogsResponse,
    DockerMount,
    DockerNetworkAttachment,
    DockerStack,
    DockerStackDiffResponse,
    DockerStacksResponse,
    DockerSummaryResponse,
    DockerTargetType,
)
from .settings import DockerComposeSettings

_CONTAINER_REF_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_HEALTH_TAG_PATTERN = re.compile(r"\((healthy|unhealthy|health:\s*starting)\)", re.IGNORECASE)
_STACK_ACTIONS = frozenset({"restart_stack", "pull_stack", "recreate_stack"})
_STATS_BATCH_TIMEOUT_SECONDS = 2.5
_MAX_LIST_STATS_CONTAINERS = 24

_CachedStats = tuple[float | None, int | None, int | None, float | None]


class DockerServiceError(Exception):
    """Domain error mapped cleanly by FastAPI routes."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def validate_container_ref(value: str) -> str:
    """Validate a container ID or name segment, rejecting traversal or blanks."""

    cleaned = value.strip()
    if not cleaned or ".." in cleaned or _CONTAINER_REF_PATTERN.fullmatch(cleaned) is None:
        raise DockerServiceError(status.HTTP_400_BAD_REQUEST, "Invalid Docker container reference")
    return cleaned


def _as_dict(value: object) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _as_list(value: object) -> list[Any]:
    return list(value) if isinstance(value, list) else []


def _format_unix_ts(raw_ts: object) -> str:
    if not isinstance(raw_ts, (int, float)) or isinstance(raw_ts, bool) or raw_ts <= 0:
        return ""
    return datetime.fromtimestamp(float(raw_ts), tz=UTC).isoformat().replace("+00:00", "Z")


def _extract_container_name(raw: Mapping[str, Any]) -> str:
    names = raw.get("Names")
    if isinstance(names, list) and names:
        return str(names[0]).lstrip("/").strip()
    raw_name = raw.get("Name")
    if isinstance(raw_name, str) and raw_name.strip():
        return raw_name.lstrip("/").strip()
    return str(raw.get("Id") or "")[:12]


def _extract_health_from_status(status_text: str, raw: Mapping[str, Any]) -> str:
    explicit = raw.get("Health")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip().lower()
    state_obj = _as_dict(raw.get("State"))
    health_obj = _as_dict(state_obj.get("Health"))
    health_status = health_obj.get("Status")
    if isinstance(health_status, str) and health_status.strip():
        return health_status.strip().lower()
    match = _HEALTH_TAG_PATTERN.search(status_text)
    if match is None:
        return "none"
    tag = match.group(1).lower()
    return "starting" if "starting" in tag else tag


def _format_list_ports(raw_ports: object) -> list[str]:
    if not isinstance(raw_ports, list):
        return []
    formatted: list[str] = []
    for item in raw_ports:
        entry = _as_dict(item)
        priv = entry.get("PrivatePort")
        if priv is None:
            continue
        proto = str(entry.get("Type") or "tcp")
        pub = entry.get("PublicPort")
        formatted.append(f"{pub}->{priv}/{proto}" if pub else f"{priv}/{proto}")
    return formatted


def _format_inspect_ports(inspect_doc: Mapping[str, Any]) -> list[str]:
    net = _as_dict(inspect_doc.get("NetworkSettings"))
    ports_map = _as_dict(net.get("Ports"))
    formatted: list[str] = []
    for container_port, bindings in sorted(ports_map.items()):
        if not isinstance(bindings, list) or not bindings:
            formatted.append(str(container_port))
            continue
        for binding in bindings:
            host_port = _as_dict(binding).get("HostPort")
            formatted.append(f"{host_port}->{container_port}" if host_port else str(container_port))
    return formatted


def _matches_container_allowlist(
    allowlist: frozenset[str],
    *,
    full_id: str,
    short_id: str,
    name: str,
) -> bool:
    candidates = {c for c in (full_id, short_id, name) if c}
    return bool(candidates & allowlist)


def _compute_cpu_percent(stats: Mapping[str, Any]) -> float | None:
    cpu_stats = _as_dict(stats.get("cpu_stats"))
    precpu_stats = _as_dict(stats.get("precpu_stats"))
    cpu_usage = _as_dict(cpu_stats.get("cpu_usage"))
    precpu_usage = _as_dict(precpu_stats.get("cpu_usage"))
    total = cpu_usage.get("total_usage")
    pre_total = precpu_usage.get("total_usage")
    system = cpu_stats.get("system_cpu_usage")
    pre_system = precpu_stats.get("system_cpu_usage")
    if (
        not isinstance(total, (int, float))
        or not isinstance(pre_total, (int, float))
        or not isinstance(system, (int, float))
        or not isinstance(pre_system, (int, float))
    ):
        return None
    cpu_delta = float(total) - float(pre_total)
    system_delta = float(system) - float(pre_system)
    if system_delta <= 0 or cpu_delta < 0:
        return 0.0
    per_cpu = cpu_usage.get("percpu_usage")
    online_cpus = cpu_stats.get("online_cpus") or (
        len(per_cpu) if isinstance(per_cpu, list) and per_cpu else 1
    )
    return round((cpu_delta / system_delta) * float(online_cpus) * 100.0, 2)


def _compute_memory_stats(stats: Mapping[str, Any]) -> tuple[int | None, int | None, float | None]:
    mem = _as_dict(stats.get("memory_stats"))
    raw_usage = mem.get("usage")
    raw_limit = mem.get("limit")
    if not isinstance(raw_usage, (int, float)):
        return None, None, None
    inner_stats = _as_dict(mem.get("stats"))
    cache = inner_stats.get("inactive_file")
    if not isinstance(cache, (int, float)):
        cache = inner_stats.get("cache", 0)
    usage = max(0, int(raw_usage) - int(cache or 0))
    limit = int(raw_limit) if isinstance(raw_limit, (int, float)) and raw_limit > 0 else None
    pct = round((usage / limit) * 100.0, 2) if limit else None
    return usage, limit, pct


def _compute_network_bytes(stats: Mapping[str, Any]) -> tuple[int | None, int | None]:
    networks = stats.get("networks")
    if not isinstance(networks, Mapping) or not networks:
        return None, None
    rx_total = 0
    tx_total = 0
    for iface in networks.values():
        entry = _as_dict(iface)
        rx_total += int(entry.get("rx_bytes") or 0)
        tx_total += int(entry.get("tx_bytes") or 0)
    return rx_total, tx_total


def _extract_pids(stats: Mapping[str, Any]) -> int | None:
    pids_stats = _as_dict(stats.get("pids_stats"))
    current = pids_stats.get("current")
    if isinstance(current, (int, float)) and not isinstance(current, bool):
        return int(current)
    return None


def _extract_mounts(inspect_doc: Mapping[str, Any]) -> list[DockerMount]:
    mounts: list[DockerMount] = []
    for item in _as_list(inspect_doc.get("Mounts")):
        entry = _as_dict(item)
        mounts.append(
            DockerMount(
                type=str(entry.get("Type") or "bind"),
                source=str(entry.get("Source") or ""),
                destination=str(entry.get("Destination") or ""),
                mode=str(entry.get("Mode") or ""),
                rw=bool(entry.get("RW", True)),
            )
        )
    return mounts


def _extract_networks(inspect_doc: Mapping[str, Any]) -> list[DockerNetworkAttachment]:
    net_settings = _as_dict(inspect_doc.get("NetworkSettings"))
    networks = _as_dict(net_settings.get("Networks"))
    items: list[DockerNetworkAttachment] = []
    for name, raw_cfg in sorted(networks.items()):
        cfg = _as_dict(raw_cfg)
        aliases = [str(a) for a in _as_list(cfg.get("Aliases")) if a]
        items.append(
            DockerNetworkAttachment(
                name=str(name),
                ip_address=str(cfg.get("IPAddress") or ""),
                mac_address=str(cfg.get("MacAddress") or ""),
                aliases=aliases,
            )
        )
    return items


def _extract_env_keys(config_obj: Mapping[str, Any]) -> list[str]:
    env_list = _as_list(config_obj.get("Env"))
    keys: list[str] = []
    seen: set[str] = set()
    for item in env_list:
        raw = str(item)
        key = raw.split("=", 1)[0].strip()
        if key and key not in seen:
            seen.add(key)
            keys.append(key)
    return keys


def _sanitize_labels(raw_labels: object) -> dict[str, str]:
    labels = _as_dict(raw_labels)
    return {str(k): redact_env_value(str(k), v) for k, v in sorted(labels.items())}


def _is_clean_exit(status_text: str) -> bool:
    return "exited (0)" in status_text.lower()


def _stack_status_from_counts(
    *,
    total: int,
    running: int,
    unhealthy: int,
) -> Literal["healthy", "degraded", "stopped"]:
    if unhealthy > 0:
        return "degraded"
    if total > 0 and running == 0:
        return "stopped"
    if running < total:
        return "degraded"
    return "healthy"


def _stack_sort_key(stack: DockerStack) -> tuple[int, int, str]:
    if stack.status == "degraded" or stack.containers_unhealthy > 0:
        tier = 0
    elif stack.drift_detected:
        tier = 1
    elif stack.status == "stopped":
        tier = 2
    else:
        tier = 3
    return (tier, 0 if stack.drift_detected else 1, stack.name)


class DockerComposeService:
    """Service layer backing Docker inventory, logs, Compose diffs, and guarded actions."""

    def __init__(
        self,
        settings: DockerComposeSettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._http_transport = transport
        self._client: BoundedClient | None = None
        self._poll_task: asyncio.Task[None] | None = None
        self._healthy = False
        self._last_container_count = 0
        self._intents = IntentStore(ttl_seconds=60.0)
        self._pending_actions: dict[str, tuple[DockerTargetType, str, DockerActionType]] = {}
        self._stats_cache: dict[str, _CachedStats] = {}
        self.exec_connector: Callable[..., Any] | None = None

    @property
    def settings(self) -> DockerComposeSettings:
        return self._settings

    @property
    def is_configured(self) -> bool:
        return self._settings.is_configured

    @property
    def is_healthy(self) -> bool:
        return self._healthy

    @property
    def client(self) -> BoundedClient:
        if self._client is None:
            raise DockerServiceError(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "Docker Compose plugin is not configured",
            )
        return self._client

    def set_client(self, client: BoundedClient) -> None:
        """Replace the HTTP client (primarily for deterministic unit testing)."""

        self._client = client

    def _build_client(self) -> BoundedClient:
        assert self._settings.api_url is not None
        headers: dict[str, str] = {"Accept": "application/json"}
        if self._settings.api_token is not None:
            token = self._settings.api_token.get_secret_value().strip()
            if token:
                headers["Authorization"] = f"Bearer {token}"

        if self._settings.is_unix_socket:
            socket_path = self._settings.unix_socket_path
            assert socket_path is not None
            transport = self._http_transport or httpx.AsyncHTTPTransport(uds=socket_path)
            raw_client = httpx.AsyncClient(
                transport=transport,
                base_url="http://docker",
                timeout=httpx.Timeout(self._settings.query_timeout_seconds),
                headers=headers,
            )
            return BoundedClient(raw_client, max_concurrency=8)

        raw_client = shared_http.build_async_client(
            self._settings.api_url,
            timeout_seconds=self._settings.query_timeout_seconds,
            verify_tls=self._settings.verify_tls,
            ca_bundle_path=self._settings.ca_bundle_path,
            headers=headers,
            transport=self._http_transport,
        )
        return BoundedClient(raw_client, max_concurrency=8)

    async def start(self) -> None:
        """Initialize the Docker Engine HTTP client and start background polling."""

        if not self._settings.is_configured:
            self._healthy = False
            return
        if self._client is None:
            self._client = self._build_client()
        self._healthy = True
        self._poll_task = asyncio.create_task(self._poll_loop(), name="docker-compose-poller")

    async def stop(self) -> None:
        """Stop polling, clear pending intents, and close HTTP resources."""

        if self._poll_task is not None:
            self._poll_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._poll_task
            self._poll_task = None
        self._intents.clear()
        self._pending_actions.clear()
        self._stats_cache.clear()
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        self._healthy = False

    def health_snapshot(self) -> PluginHealth:
        """Return a side-effect-free health snapshot without URLs, sockets, or tokens."""

        if not self._settings.is_configured:
            return PluginHealth(
                status=HealthStatus.HEALTHY,
                details={"configured": False},
            )
        return PluginHealth(
            status=HealthStatus.HEALTHY if self._healthy else HealthStatus.DEGRADED,
            details={
                "configured": True,
                "healthy": self._healthy,
                "containers": self._last_container_count,
            },
        )

    async def poll_health_once(self) -> bool:
        """Execute one background Docker Engine inventory ping."""

        if not self._settings.is_configured or self._client is None:
            self._healthy = False
            return False
        try:
            response = await self._client.get(
                self._api_path("/containers/json"),
                params={"all": "true"},
            )
            if not (200 <= response.status_code < 300):
                self._healthy = False
                return False
            data = response.json()
        except (httpx.HTTPError, ValueError):
            self._healthy = False
            return False
        if not isinstance(data, list):
            self._healthy = False
            return False
        self._last_container_count = len(data)
        self._healthy = True
        return True

    async def _poll_loop(self) -> None:
        while True:
            try:
                await self.poll_health_once()
            except Exception:
                self._healthy = False
            await asyncio.sleep(self._settings.poll_interval_seconds)

    def _api_path(self, suffix: str) -> str:
        return f"/{self._settings.api_version}{suffix}"

    def _require_configured(self) -> BoundedClient:
        if not self._settings.is_configured or self._client is None:
            raise DockerServiceError(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "Docker Compose plugin is not configured",
            )
        return self._client

    def _is_container_action_allowed(
        self,
        *,
        full_id: str,
        short_id: str,
        name: str,
        project: str,
    ) -> bool:
        if self._settings.read_only:
            return False
        allowed_c = frozenset(self._settings.allowed_containers)
        if _matches_container_allowlist(allowed_c, full_id=full_id, short_id=short_id, name=name):
            return True
        return bool(project and project in frozenset(self._settings.allowed_projects))

    def _is_exec_allowed(
        self,
        *,
        full_id: str,
        short_id: str,
        name: str,
        state: str,
    ) -> bool:
        if not self._settings.enable_exec or state != "running":
            return False
        allowed = frozenset(self._settings.allowed_exec_containers)
        return _matches_container_allowlist(allowed, full_id=full_id, short_id=short_id, name=name)

    def _normalize_list_container(
        self,
        raw: Mapping[str, Any],
        *,
        stats_override: _CachedStats | None = None,
    ) -> DockerContainer:
        full_id = str(raw.get("Id") or "")
        short_id = full_id[:12]
        name = _extract_container_name(raw)
        labels = _as_dict(raw.get("Labels"))
        project = str(labels.get("com.docker.compose.project") or "").strip()
        service = str(labels.get("com.docker.compose.service") or "").strip()
        state = str(raw.get("State") or "unknown").lower()
        status_text = str(raw.get("Status") or "")
        health_status = _extract_health_from_status(status_text, raw)
        action_ok = self._is_container_action_allowed(
            full_id=full_id,
            short_id=short_id,
            name=name,
            project=project,
        )
        cached = (
            stats_override
            if stats_override is not None
            else (self._stats_cache.get(full_id) if state == "running" else None)
        )
        cpu_pct, mem_usage, mem_limit, mem_pct = cached or (None, None, None, None)
        return DockerContainer(
            id=full_id,
            short_id=short_id,
            name=name,
            image=str(raw.get("Image") or ""),
            state=state,
            health_status=health_status,
            status_text=status_text,
            project=project,
            service=service,
            created_at=_format_unix_ts(raw.get("Created")),
            ports=_format_list_ports(raw.get("Ports")),
            cpu_percent=cpu_pct,
            mem_usage_bytes=mem_usage,
            mem_limit_bytes=mem_limit,
            mem_percent=mem_pct,
            allowed_actions=["start", "stop", "restart"] if action_ok else [],
            exec_allowed=self._is_exec_allowed(
                full_id=full_id,
                short_id=short_id,
                name=name,
                state=state,
            ),
        )

    def _group_stacks(
        self,
        raw_containers: Sequence[Mapping[str, Any]],
        containers: list[DockerContainer],
        *,
        drift_by_project: Mapping[str, bool] | None = None,
    ) -> list[DockerStack]:
        by_project: dict[str, list[tuple[Mapping[str, Any], DockerContainer]]] = {}
        for raw, container in zip(raw_containers, containers, strict=True):
            if container.project:
                by_project.setdefault(container.project, []).append((raw, container))

        allowed_projects = frozenset(self._settings.allowed_projects)
        drift_lookup = drift_by_project or {}
        stacks: list[DockerStack] = []
        for project, items in sorted(by_project.items()):
            services = sorted({c.service for _, c in items if c.service})
            config_files = self._collect_config_files(items)
            working_dir = self._collect_working_dir(items)
            total = len(items)
            running = sum(1 for _, c in items if c.state == "running")
            unhealthy = sum(1 for _, c in items if c.health_status == "unhealthy")
            exited = sum(1 for _, c in items if c.state in {"exited", "dead"})
            stack_status = _stack_status_from_counts(
                total=total,
                running=running,
                unhealthy=unhealthy,
            )
            action_ok = not self._settings.read_only and project in allowed_projects
            stacks.append(
                DockerStack(
                    name=project,
                    status=stack_status,
                    containers_total=total,
                    containers_running=running,
                    containers_unhealthy=unhealthy,
                    containers_exited=exited,
                    services=services,
                    config_files=config_files,
                    working_dir=working_dir,
                    has_compose_file=has_compose_file(self._settings.compose_projects_dir, project),
                    drift_detected=bool(drift_lookup.get(project, False)),
                    allowed_actions=(
                        ["restart_stack", "pull_stack", "recreate_stack"] if action_ok else []
                    ),
                )
            )
        stacks.sort(key=_stack_sort_key)
        return stacks

    @staticmethod
    def _collect_config_files(
        items: list[tuple[Mapping[str, Any], DockerContainer]],
    ) -> list[str]:
        files: set[str] = set()
        for raw, _ in items:
            labels = _as_dict(raw.get("Labels"))
            raw_cfg = str(labels.get("com.docker.compose.config-files") or "")
            for part in raw_cfg.split(","):
                cleaned = part.strip()
                if cleaned:
                    files.add(cleaned)
        return sorted(files)

    @staticmethod
    def _collect_working_dir(
        items: list[tuple[Mapping[str, Any], DockerContainer]],
    ) -> str:
        for raw, _ in items:
            labels = _as_dict(raw.get("Labels"))
            wd = str(labels.get("com.docker.compose.project.working_dir") or "").strip()
            if wd:
                return wd
        return ""

    async def _fetch_raw_containers(self) -> list[dict[str, Any]]:
        payload = await self._request_json(
            "GET",
            self._api_path("/containers/json"),
            params={"all": "true"},
        )
        if not isinstance(payload, list):
            raise DockerServiceError(
                status.HTTP_502_BAD_GATEWAY,
                "Docker Engine returned invalid container inventory payload",
            )
        items = [_as_dict(item) for item in payload if isinstance(item, Mapping)]
        self._last_container_count = len(items)
        self._healthy = True
        return items

    async def get_summary(self) -> DockerSummaryResponse:
        """Return inventory counts and attention issues (docker.inventory capability)."""

        if not self._settings.is_configured or self._client is None:
            return DockerSummaryResponse(
                configured=False,
                read_only=self._settings.read_only,
                stacks_total=0,
                stacks_healthy=0,
                containers_total=0,
                containers_running=0,
                containers_unhealthy=0,
                containers_exited=0,
                issues=[],
            )
        raw_items = await self._fetch_raw_containers()
        containers = [self._normalize_list_container(item) for item in raw_items]
        stacks = self._group_stacks(raw_items, containers)
        issues = self._build_attention_items(containers, stacks)
        return DockerSummaryResponse(
            configured=True,
            read_only=self._settings.read_only,
            stacks_total=len(stacks),
            stacks_healthy=sum(1 for s in stacks if s.status == "healthy"),
            containers_total=len(containers),
            containers_running=sum(1 for c in containers if c.state == "running"),
            containers_unhealthy=sum(1 for c in containers if c.health_status == "unhealthy"),
            containers_exited=sum(1 for c in containers if c.state in {"exited", "dead"}),
            issues=issues,
        )

    @staticmethod
    def _build_attention_items(
        containers: list[DockerContainer],
        stacks: list[DockerStack],
    ) -> list[DockerAttentionItem]:
        issues: list[DockerAttentionItem] = []
        for container in containers:
            if container.health_status == "unhealthy":
                issues.append(
                    DockerAttentionItem(
                        id=f"container_unhealthy:{container.short_id}",
                        kind="container_unhealthy",
                        target=container.name,
                        severity="danger",
                        detail=container.status_text or "Container healthcheck failing",
                    )
                )
            elif container.state in {"exited", "dead"}:
                severity: Literal["warning", "danger"] = (
                    "warning"
                    if container.state == "exited" and _is_clean_exit(container.status_text)
                    else "danger"
                )
                issues.append(
                    DockerAttentionItem(
                        id=f"container_exited:{container.short_id}",
                        kind="container_exited",
                        target=container.name,
                        severity=severity,
                        detail=container.status_text or f"Container {container.state}",
                    )
                )
        for stack in stacks:
            if stack.status != "healthy":
                sev: Literal["warning", "danger"] = (
                    "danger"
                    if stack.containers_unhealthy > 0 or stack.containers_running == 0
                    else "warning"
                )
                issues.append(
                    DockerAttentionItem(
                        id=f"stack_degraded:{stack.name}",
                        kind="stack_degraded",
                        target=stack.name,
                        severity=sev,
                        detail=(
                            f"{stack.containers_running}/{stack.containers_total} running"
                            + (
                                f", {stack.containers_unhealthy} unhealthy"
                                if stack.containers_unhealthy
                                else ""
                            )
                        ),
                    )
                )
        return issues

    async def _check_project_drift(
        self,
        project: str,
        raw_items: Sequence[Mapping[str, Any]],
    ) -> bool:
        try:
            compose_path, compose_label = resolve_compose_file(
                self._settings.compose_projects_dir,
                project,
            )
            inspections = await self._inspect_project_containers(
                raw_items,
                project,
                affect_health=False,
            )
            diff = build_stack_diff(
                project=project,
                compose_path=compose_path,
                compose_label=compose_label,
                running_inspections=inspections,
            )
            return diff.has_changes
        except (ComposeDiffError, DockerServiceError, TimeoutError):
            return False

    async def _detect_stacks_drift(
        self,
        raw_items: Sequence[Mapping[str, Any]],
        stacks: Sequence[DockerStack],
    ) -> dict[str, bool]:
        projects = [stack.name for stack in stacks if stack.has_compose_file]
        if not projects:
            return {}
        try:
            async with asyncio.timeout(_STATS_BATCH_TIMEOUT_SECONDS):
                results = await asyncio.gather(
                    *(self._check_project_drift(project, raw_items) for project in projects)
                )
        except TimeoutError:
            return {}
        return dict(zip(projects, results, strict=True))

    async def list_stacks(self) -> DockerStacksResponse:
        """List Compose stacks aggregated from Docker container labels."""

        if not self._settings.is_configured or self._client is None:
            return DockerStacksResponse(
                configured=False,
                read_only=self._settings.read_only,
                stacks=[],
            )
        raw_items = await self._fetch_raw_containers()
        containers = [self._normalize_list_container(item) for item in raw_items]
        initial_stacks = self._group_stacks(raw_items, containers)
        drift_by_project = await self._detect_stacks_drift(raw_items, initial_stacks)
        stacks = self._group_stacks(raw_items, containers, drift_by_project=drift_by_project)
        return DockerStacksResponse(
            configured=True,
            read_only=self._settings.read_only,
            stacks=stacks,
        )

    async def _fetch_cached_stats_for_id(
        self,
        container_id: str,
    ) -> tuple[str, _CachedStats | None]:
        stats_doc = await self._fetch_container_stats_safe(container_id)
        if not stats_doc:
            return container_id, self._stats_cache.get(container_id)
        cpu_pct = _compute_cpu_percent(stats_doc)
        mem_usage, mem_limit, mem_pct = _compute_memory_stats(stats_doc)
        entry: _CachedStats = (cpu_pct, mem_usage, mem_limit, mem_pct)
        self._stats_cache[container_id] = entry
        return container_id, entry

    async def _collect_running_stats(
        self,
        raw_items: Sequence[Mapping[str, Any]],
    ) -> dict[str, _CachedStats]:
        running_ids = [
            str(item.get("Id") or "")
            for item in raw_items
            if str(item.get("State") or "").lower() == "running" and item.get("Id")
        ][:_MAX_LIST_STATS_CONTAINERS]
        if not running_ids:
            return {}
        try:
            async with asyncio.timeout(_STATS_BATCH_TIMEOUT_SECONDS):
                pairs = await asyncio.gather(
                    *(self._fetch_cached_stats_for_id(cid) for cid in running_ids)
                )
        except TimeoutError:
            return {cid: self._stats_cache[cid] for cid in running_ids if cid in self._stats_cache}
        return {cid: val for cid, val in pairs if val is not None}

    async def list_containers(self, *, project: str | None = None) -> DockerContainersResponse:
        """List Docker containers, optionally filtered by Compose project name."""

        safe_project = validate_compose_project_name(project) if project else None
        if not self._settings.is_configured or self._client is None:
            return DockerContainersResponse(
                configured=False,
                read_only=self._settings.read_only,
                containers=[],
            )
        raw_items = await self._fetch_raw_containers()
        if safe_project is not None:
            raw_items = [
                item
                for item in raw_items
                if str(_as_dict(item.get("Labels")).get("com.docker.compose.project") or "").strip()
                == safe_project
            ]
        stats_map = await self._collect_running_stats(raw_items)
        containers = [
            self._normalize_list_container(
                item,
                stats_override=stats_map.get(str(item.get("Id") or "")),
            )
            for item in raw_items
        ]
        return DockerContainersResponse(
            configured=True,
            read_only=self._settings.read_only,
            containers=containers,
        )

    async def inspect_container_raw(
        self,
        container_id: str,
        *,
        affect_health: bool = True,
    ) -> dict[str, Any]:
        """Inspect a container via Docker Engine API."""

        ref = validate_container_ref(container_id)
        self._require_configured()
        payload = await self._request_json(
            "GET",
            self._api_path(f"/containers/{quote(ref, safe='')}/json"),
            not_found_detail=f"Docker container not found: {ref}",
            affect_health=affect_health,
        )
        return _as_dict(payload)

    async def _fetch_container_stats_safe(self, container_id: str) -> dict[str, Any]:
        try:
            payload = await self._request_json(
                "GET",
                self._api_path(f"/containers/{quote(container_id, safe='')}/stats"),
                params={"stream": "false"},
                not_found_detail=f"Docker container stats unavailable: {container_id}",
                affect_health=False,
            )
        except DockerServiceError:
            return {}
        return _as_dict(payload)

    async def _inspect_project_containers(
        self,
        raw_items: Sequence[Mapping[str, Any]],
        project: str,
        *,
        affect_health: bool = True,
    ) -> list[Mapping[str, Any]]:
        matching_ids = [
            str(raw.get("Id") or "")
            for raw in raw_items
            if str(_as_dict(raw.get("Labels")).get("com.docker.compose.project") or "").strip()
            == project
            and raw.get("Id")
        ]
        if not matching_ids:
            return []
        return list(
            await asyncio.gather(
                *(
                    self.inspect_container_raw(cid, affect_health=affect_health)
                    for cid in matching_ids
                )
            )
        )

    async def get_container_detail(self, container_id: str) -> DockerContainerDetailResponse:
        """Fetch container inspect metadata (env keys only) and one-shot resource stats."""

        inspect_doc = await self.inspect_container_raw(container_id)
        full_id = str(inspect_doc.get("Id") or "")
        short_id = full_id[:12]
        name = _extract_container_name(inspect_doc)
        config_obj = _as_dict(inspect_doc.get("Config"))
        state_obj = _as_dict(inspect_doc.get("State"))
        labels = _sanitize_labels(config_obj.get("Labels"))
        project = labels.get("com.docker.compose.project", "")
        service = labels.get("com.docker.compose.service", "")
        state = str(state_obj.get("Status") or "unknown").lower()
        health_obj = _as_dict(state_obj.get("Health"))
        health_status = str(health_obj.get("Status") or "none").lower()

        stats_doc = (
            await self._fetch_container_stats_safe(full_id or container_id)
            if state == "running"
            else {}
        )
        cpu_pct = _compute_cpu_percent(stats_doc)
        mem_usage, mem_limit, mem_pct = _compute_memory_stats(stats_doc)
        if state == "running" and full_id and stats_doc:
            self._stats_cache[full_id] = (cpu_pct, mem_usage, mem_limit, mem_pct)
        net_rx, net_tx = _compute_network_bytes(stats_doc)
        raw_exit = state_obj.get("ExitCode")
        exit_code = (
            int(raw_exit) if isinstance(raw_exit, int) and not isinstance(raw_exit, bool) else None
        )
        action_ok = self._is_container_action_allowed(
            full_id=full_id,
            short_id=short_id,
            name=name,
            project=project,
        )

        return DockerContainerDetailResponse(
            id=full_id,
            short_id=short_id,
            name=name,
            image=str(config_obj.get("Image") or ""),
            state=state,
            health_status=health_status,
            status_text=str(state_obj.get("Status") or ""),
            project=project,
            service=service,
            created_at=str(inspect_doc.get("Created") or ""),
            started_at=str(state_obj.get("StartedAt") or ""),
            restart_count=int(inspect_doc.get("RestartCount") or 0),
            exit_code=exit_code,
            command=[str(arg) for arg in _as_list(config_obj.get("Cmd"))],
            ports=_format_inspect_ports(inspect_doc),
            cpu_percent=cpu_pct,
            mem_usage_bytes=mem_usage,
            mem_limit_bytes=mem_limit,
            mem_percent=mem_pct,
            net_rx_bytes=net_rx,
            net_tx_bytes=net_tx,
            pids=_extract_pids(stats_doc),
            mounts=_extract_mounts(inspect_doc),
            networks=_extract_networks(inspect_doc),
            env_keys=_extract_env_keys(config_obj),
            labels=labels,
            allowed_actions=["start", "stop", "restart"] if action_ok else [],
            exec_allowed=self._is_exec_allowed(
                full_id=full_id,
                short_id=short_id,
                name=name,
                state=state,
            ),
        )

    async def get_stack_diff(self, project: str) -> DockerStackDiffResponse:
        """Compare desired Compose YAML (secrets redacted) against running project containers."""

        self._require_configured()
        try:
            compose_path, compose_label = resolve_compose_file(
                self._settings.compose_projects_dir,
                project,
            )
        except ComposeDiffError as exc:
            raise DockerServiceError(exc.status_code, exc.detail) from exc

        safe_project = validate_compose_project_name(project)
        raw_items = await self._fetch_raw_containers()
        inspections = await self._inspect_project_containers(raw_items, safe_project)

        try:
            return build_stack_diff(
                project=safe_project,
                compose_path=compose_path,
                compose_label=compose_label,
                running_inspections=inspections,
            )
        except ComposeDiffError as exc:
            raise DockerServiceError(exc.status_code, exc.detail) from exc

    async def get_logs(
        self,
        container_id: str,
        *,
        tail: int = 200,
        timestamps: bool = True,
    ) -> DockerLogsResponse:
        """Fetch and demultiplex bounded historical logs for one container."""

        ref = validate_container_ref(container_id)
        inspect_doc = await self.inspect_container_raw(ref)
        full_id = str(inspect_doc.get("Id") or ref)
        container_name = _extract_container_name(inspect_doc)
        tty = bool(_as_dict(inspect_doc.get("Config")).get("Tty", False))

        client = self._require_configured()
        raw_bytes = await self._request_bytes(
            client,
            self._api_path(f"/containers/{quote(full_id, safe='')}/logs"),
            params={
                "stdout": "true",
                "stderr": "true",
                "tail": str(tail),
                "timestamps": "true" if timestamps else "false",
            },
            not_found_detail=f"Docker container not found: {ref}",
        )
        lines = demux_docker_logs(raw_bytes, tty=tty, timestamps=timestamps)
        return DockerLogsResponse(
            container_id=full_id,
            container_name=container_name,
            lines=lines,
        )

    async def prepare_log_stream(self, container_id: str) -> tuple[str, bool]:
        """Validate and inspect container before opening an SSE log stream."""

        ref = validate_container_ref(container_id)
        inspect_doc = await self.inspect_container_raw(ref)
        full_id = str(inspect_doc.get("Id") or ref)
        tty = bool(_as_dict(inspect_doc.get("Config")).get("Tty", False))
        return full_id, tty

    async def stream_logs(
        self,
        *,
        container_id: str,
        tty: bool,
        tail: int = 100,
        timestamps: bool = False,
    ) -> AsyncIterator[str]:
        """Stream follow=true demultiplexed container logs as SSE events."""

        client = self._require_configured()
        demuxer = DockerLogDemuxer(tty=tty, timestamps=timestamps)
        path = self._api_path(f"/containers/{quote(container_id, safe='')}/logs")
        params = {
            "stdout": "true",
            "stderr": "true",
            "follow": "true",
            "tail": str(tail),
            "timestamps": "true" if timestamps else "false",
        }
        try:
            async with client.stream(
                "GET",
                path,
                params=params,
                headers={"Accept": "*/*"},
            ) as resp:
                if not (200 <= resp.status_code < 300):
                    yield format_sse_event(
                        json.dumps({"reason": f"Docker returned HTTP {resp.status_code}"}),
                        event="error",
                    )
                    return
                async for chunk in resp.aiter_bytes():
                    for line in demuxer.feed(chunk):
                        yield format_sse_event(line.model_dump_json(), event="log")
                for line in demuxer.finish():
                    yield format_sse_event(line.model_dump_json(), event="log")
            yield format_sse_event("{}", event="end")
        except httpx.HTTPError as exc:
            yield format_sse_event(
                json.dumps({"reason": f"stream error ({type(exc).__name__})"}),
                event="error",
            )

    async def preview_action(
        self,
        *,
        req: DockerActionPreviewRequest,
        actor: str,
        actor_role: str,
        plugin: object,
    ) -> DockerActionPreviewResponse:
        """Enforce RBAC, read_only, allowlist, fail-closed audit, and issue single-use intent."""

        self._require_configured()
        await self._enforce_action_rbac_and_writable(
            actor=actor,
            actor_role=actor_role,
            action=req.action,
            target=req.target,
            plugin=plugin,
        )
        canonical_target, risk, warnings = await self._validate_and_authorize_target(
            req=req,
            actor=actor,
            plugin=plugin,
        )
        require_audit_recorder(plugin, self._settings.read_only)

        payload = {
            "target_type": req.target_type,
            "target": canonical_target,
            "action": req.action,
        }
        if len(self._pending_actions) >= 1024:
            oldest = next(iter(self._pending_actions))
            self._pending_actions.pop(oldest, None)

        intent = self._intents.issue(
            actor=actor,
            plugin_id="docker_compose",
            action_id=req.action,
            target=canonical_target,
            risk=risk,
            payload=payload,
        )
        self._pending_actions[intent.token] = (req.target_type, canonical_target, req.action)
        return DockerActionPreviewResponse(
            token=intent.token,
            action_id=req.action,
            target_type=req.target_type,
            target=canonical_target,
            risk=risk,
            summary=self._describe_action(req.target_type, req.action, canonical_target),
            warnings=warnings,
            expires_at=intent.expires_at_utc,
        )

    async def execute_action(
        self,
        *,
        token: str,
        actor: str,
        actor_role: str,
        plugin: object,
    ) -> DockerActionExecuteResponse:
        """Re-verify policy, consume single-use intent, execute Docker action, and audit."""

        self._require_configured()
        if actor_role not in {"operator", "admin"}:
            raise DockerServiceError(
                status.HTTP_403_FORBIDDEN,
                "Insufficient role permissions for Docker actions",
            )
        if self._settings.read_only:
            raise DockerServiceError(
                status.HTTP_403_FORBIDDEN,
                "Docker Compose plugin is in read-only mode",
            )
        recorder = require_audit_recorder(plugin, self._settings.read_only)
        assert recorder is not None

        pending = self._pending_actions.pop(token, None)
        if pending is None:
            raise DockerServiceError(
                status.HTTP_404_NOT_FOUND,
                "Confirmation intent was not found or already used",
            )
        target_type, target, action = pending
        try:
            intent = self._intents.consume(
                token,
                actor=actor,
                plugin_id="docker_compose",
                action_id=action,
                target=target,
                payload={"target_type": target_type, "target": target, "action": action},
            )
        except IntentNotFoundError as exc:
            raise DockerServiceError(status.HTTP_404_NOT_FOUND, str(exc)) from exc
        except IntentExpiredError as exc:
            raise DockerServiceError(status.HTTP_410_GONE, str(exc)) from exc
        except (IntentMismatchError, IntentRejectedError) as exc:
            raise DockerServiceError(status.HTTP_403_FORBIDDEN, str(exc)) from exc

        req = DockerActionPreviewRequest(target_type=target_type, target=target, action=action)
        await self._validate_and_authorize_target(req=req, actor=actor, plugin=plugin)

        if target_type == "stack":
            if action == "pull_stack":
                return await self._execute_pull_stack(
                    project=target,
                    risk=intent.risk,
                    actor=actor,
                    recorder=recorder,
                )
            return await self._execute_stack_restart(
                project=target,
                action_id=action,
                risk=intent.risk,
                actor=actor,
                recorder=recorder,
            )
        return await self._execute_container_action(
            container_ref=target,
            action=action,
            risk=intent.risk,
            actor=actor,
            recorder=recorder,
        )

    async def _enforce_action_rbac_and_writable(
        self,
        *,
        actor: str,
        actor_role: str,
        action: str,
        target: str,
        plugin: object,
    ) -> None:
        if actor_role not in {"operator", "admin"}:
            await self._record_denied_action(
                plugin=plugin,
                actor=actor,
                action=f"docker.{action}",
                target=target,
                reason=f"Role '{actor_role}' is not permitted to run Docker actions",
            )
            raise DockerServiceError(
                status.HTTP_403_FORBIDDEN,
                "Insufficient role permissions for Docker actions",
            )
        if self._settings.read_only:
            raise DockerServiceError(
                status.HTTP_403_FORBIDDEN,
                "Docker Compose plugin is in read-only mode",
            )

    async def _validate_and_authorize_target(
        self,
        *,
        req: DockerActionPreviewRequest,
        actor: str,
        plugin: object,
    ) -> tuple[str, RiskLevel, list[str]]:
        if req.target_type == "stack":
            return await self._authorize_stack_target(req=req, actor=actor, plugin=plugin)
        return await self._authorize_container_target(req=req, actor=actor, plugin=plugin)

    async def _authorize_stack_target(
        self,
        *,
        req: DockerActionPreviewRequest,
        actor: str,
        plugin: object,
    ) -> tuple[str, RiskLevel, list[str]]:
        if req.action not in _STACK_ACTIONS:
            raise DockerServiceError(
                status.HTTP_400_BAD_REQUEST,
                "stack target only supports restart_stack, pull_stack, or recreate_stack actions",
            )
        project = validate_compose_project_name(req.target)
        if project not in frozenset(self._settings.allowed_projects):
            await self._record_denied_action(
                plugin=plugin,
                actor=actor,
                action=f"docker.{req.action}",
                target=project,
                reason=f"Project is not in allowed_projects: {project}",
            )
            raise DockerServiceError(
                status.HTTP_403_FORBIDDEN,
                f"Project is not in allowed_projects: {project}",
            )
        raw_items = await self._fetch_raw_containers()
        stack_containers = [
            raw
            for raw in raw_items
            if str(_as_dict(raw.get("Labels")).get("com.docker.compose.project") or "").strip()
            == project
        ]
        if not stack_containers:
            raise DockerServiceError(
                status.HTTP_404_NOT_FOUND,
                f"Compose stack not found: {project}",
            )
        if req.action == "pull_stack":
            return (
                project,
                RiskLevel.REVERSIBLE,
                [
                    f"Pulls configured images for {len(stack_containers)} "
                    f"container(s) in stack '{project}'."
                ],
            )
        return (
            project,
            RiskLevel.SENSITIVE,
            [f"Sequentially restarts {len(stack_containers)} container(s) in stack '{project}'."],
        )

    async def _authorize_container_target(
        self,
        *,
        req: DockerActionPreviewRequest,
        actor: str,
        plugin: object,
    ) -> tuple[str, RiskLevel, list[str]]:
        if req.action not in {"start", "stop", "restart"}:
            raise DockerServiceError(
                status.HTTP_400_BAD_REQUEST,
                "container target only supports start, stop, or restart actions",
            )
        ref = validate_container_ref(req.target)
        allowed_containers = frozenset(self._settings.allowed_containers)

        try:
            inspect_doc = await self.inspect_container_raw(ref)
        except DockerServiceError as exc:
            if exc.status_code == status.HTTP_404_NOT_FOUND and ref not in allowed_containers:
                raise DockerServiceError(
                    status.HTTP_403_FORBIDDEN,
                    f"Container is not in allowlist: {ref}",
                ) from exc
            raise

        full_id = str(inspect_doc.get("Id") or ref)
        short_id = full_id[:12]
        name = _extract_container_name(inspect_doc)
        labels = _as_dict(_as_dict(inspect_doc.get("Config")).get("Labels"))
        project = str(labels.get("com.docker.compose.project") or "").strip()

        if not self._is_container_action_allowed(
            full_id=full_id,
            short_id=short_id,
            name=name,
            project=project,
        ):
            await self._record_denied_action(
                plugin=plugin,
                actor=actor,
                action=f"docker.{req.action}",
                target=name or ref,
                reason=f"Container '{name or ref}' is outside allowed_containers/allowed_projects",
            )
            raise DockerServiceError(
                status.HTTP_403_FORBIDDEN,
                f"Container is not in allowed_containers or allowed_projects: {name or ref}",
            )
        risk = RiskLevel.SENSITIVE if req.action == "stop" else RiskLevel.REVERSIBLE
        warnings = (
            ["Stopping container interrupts active traffic until restarted."]
            if req.action == "stop"
            else []
        )
        return name or ref, risk, warnings

    async def _record_denied_action(
        self,
        *,
        plugin: object,
        actor: str,
        action: str,
        target: str,
        reason: str,
    ) -> None:
        recorder = _resolve_audit_recorder(plugin)
        if recorder is None:
            return
        with contextlib.suppress(Exception):
            await recorder.record(
                AuditRecordInput(
                    plugin_id="docker_compose",
                    actor=actor,
                    action=action,
                    target=target,
                    risk=RiskLevel.SENSITIVE,
                    outcome="denied",
                    reason=reason,
                )
            )

    @staticmethod
    def _describe_action(target_type: DockerTargetType, action: str, target: str) -> str:
        if target_type == "stack":
            descriptions = {
                "restart_stack": f"Restart all containers in Docker Compose stack '{target}'",
                "pull_stack": f"Pull images for Docker Compose stack '{target}'",
                "recreate_stack": f"Recreate/restart Docker Compose stack '{target}'",
            }
            return descriptions.get(action, f"Run '{action}' on Docker Compose stack '{target}'")
        return f"Run Docker '{action}' on container '{target}'"

    async def _execute_container_action(
        self,
        *,
        container_ref: str,
        action: DockerActionType,
        risk: RiskLevel,
        actor: str,
        recorder: AuditRecorderProtocol,
    ) -> DockerActionExecuteResponse:
        client = self._require_configured()
        path = self._api_path(f"/containers/{quote(container_ref, safe='')}/{action}")
        try:
            response = await client.post(path)
        except httpx.HTTPError as exc:
            audit_entry = await recorder.record(
                AuditRecordInput(
                    plugin_id="docker_compose",
                    actor=actor,
                    action=f"docker.{action}",
                    target=container_ref,
                    risk=risk,
                    outcome="failed",
                    reason=f"Docker Engine request failed ({type(exc).__name__})",
                )
            )
            return DockerActionExecuteResponse(
                audit_id=audit_entry.id,
                action_id=action,
                target=container_ref,
                status="failed",
                message=f"Docker {action} failed due to upstream error",
            )

        accepted_statuses = {200, 204} | ({304} if action in {"start", "stop"} else set())
        if response.status_code not in accepted_statuses:
            audit_entry = await recorder.record(
                AuditRecordInput(
                    plugin_id="docker_compose",
                    actor=actor,
                    action=f"docker.{action}",
                    target=container_ref,
                    risk=risk,
                    outcome="failed",
                    reason=f"Docker Engine rejected {action} with HTTP {response.status_code}",
                    metadata={"upstream_status": response.status_code},
                )
            )
            return DockerActionExecuteResponse(
                audit_id=audit_entry.id,
                action_id=action,
                target=container_ref,
                status="failed",
                message=f"Docker returned HTTP {response.status_code} for {action}",
                details={"upstream_status": response.status_code},
            )

        msg = f"Docker {action} completed for {container_ref}"
        audit_entry = await recorder.record(
            AuditRecordInput(
                plugin_id="docker_compose",
                actor=actor,
                action=f"docker.{action}",
                target=container_ref,
                risk=risk,
                outcome="succeeded",
                reason=msg,
                metadata={"upstream_status": response.status_code},
            )
        )
        return DockerActionExecuteResponse(
            audit_id=audit_entry.id,
            action_id=action,
            target=container_ref,
            status="succeeded",
            message=msg,
            details={"upstream_status": response.status_code},
        )

    async def _execute_stack_restart(
        self,
        *,
        project: str,
        action_id: DockerActionType,
        risk: RiskLevel,
        actor: str,
        recorder: AuditRecorderProtocol,
    ) -> DockerActionExecuteResponse:
        client = self._require_configured()
        raw_items = await self._fetch_raw_containers()
        targets = sorted(
            [
                (
                    str(_as_dict(raw.get("Labels")).get("com.docker.compose.service") or ""),
                    _extract_container_name(raw),
                    str(raw.get("Id") or ""),
                )
                for raw in raw_items
                if str(_as_dict(raw.get("Labels")).get("com.docker.compose.project") or "").strip()
                == project
            ]
        )
        restarted: list[str] = []
        for _, cname, cid in targets:
            ref = cid or cname
            try:
                restart_path = self._api_path(f"/containers/{quote(ref, safe='')}/restart")
                resp = await client.post(restart_path)
            except httpx.HTTPError as exc:
                return await self._record_stack_failure(
                    recorder=recorder,
                    actor=actor,
                    project=project,
                    action_id=action_id,
                    risk=risk,
                    completed=restarted,
                    failed_item=cname,
                    reason=f"Docker Engine request failed on {cname} ({type(exc).__name__})",
                )
            if not (200 <= resp.status_code < 300):
                return await self._record_stack_failure(
                    recorder=recorder,
                    actor=actor,
                    project=project,
                    action_id=action_id,
                    risk=risk,
                    completed=restarted,
                    failed_item=cname,
                    reason=f"Docker returned HTTP {resp.status_code} restarting {cname}",
                )
            restarted.append(cname)

        verb = "Restarted" if action_id == "restart_stack" else "Recreated"
        msg = f"{verb} stack '{project}' ({len(restarted)} container(s) restarted)"
        audit_entry = await recorder.record(
            AuditRecordInput(
                plugin_id="docker_compose",
                actor=actor,
                action=f"docker.{action_id}",
                target=project,
                risk=risk,
                outcome="succeeded",
                reason=msg,
                metadata={"restarted_count": len(restarted)},
            )
        )
        return DockerActionExecuteResponse(
            audit_id=audit_entry.id,
            action_id=action_id,
            target=project,
            status="succeeded",
            message=msg,
            details={"restarted_containers": restarted, "count": len(restarted)},
        )

    async def _execute_pull_stack(
        self,
        *,
        project: str,
        risk: RiskLevel,
        actor: str,
        recorder: AuditRecorderProtocol,
    ) -> DockerActionExecuteResponse:
        client = self._require_configured()
        raw_items = await self._fetch_raw_containers()
        images = self._collect_project_images(raw_items, project)
        pulled: list[str] = []
        for image in images:
            try:
                resp = await client.post(
                    self._api_path("/images/create"),
                    params={"fromImage": image},
                )
            except httpx.HTTPError as exc:
                return await self._record_stack_failure(
                    recorder=recorder,
                    actor=actor,
                    project=project,
                    action_id="pull_stack",
                    risk=risk,
                    completed=pulled,
                    failed_item=image,
                    reason=f"Docker Engine image pull failed for {image} ({type(exc).__name__})",
                )
            if not (200 <= resp.status_code < 300):
                return await self._record_stack_failure(
                    recorder=recorder,
                    actor=actor,
                    project=project,
                    action_id="pull_stack",
                    risk=risk,
                    completed=pulled,
                    failed_item=image,
                    reason=f"Docker returned HTTP {resp.status_code} pulling {image}",
                )
            pulled.append(image)

        msg = f"Pulled images for stack '{project}' ({len(pulled)} image(s))"
        audit_entry = await recorder.record(
            AuditRecordInput(
                plugin_id="docker_compose",
                actor=actor,
                action="docker.pull_stack",
                target=project,
                risk=risk,
                outcome="succeeded",
                reason=msg,
                metadata={"pulled_count": len(pulled)},
            )
        )
        return DockerActionExecuteResponse(
            audit_id=audit_entry.id,
            action_id="pull_stack",
            target=project,
            status="succeeded",
            message=msg,
            details={"pulled_images": pulled, "count": len(pulled)},
        )

    @staticmethod
    def _collect_project_images(
        raw_items: Sequence[Mapping[str, Any]],
        project: str,
    ) -> list[str]:
        seen: set[str] = set()
        images: list[str] = []
        entries = sorted(
            (
                str(_as_dict(raw.get("Labels")).get("com.docker.compose.service") or ""),
                _extract_container_name(raw),
                str(raw.get("Image") or "").strip(),
            )
            for raw in raw_items
            if str(_as_dict(raw.get("Labels")).get("com.docker.compose.project") or "").strip()
            == project
        )
        for _, _, image in entries:
            if image and image not in seen:
                seen.add(image)
                images.append(image)
        return images

    @staticmethod
    async def _record_stack_failure(
        *,
        recorder: AuditRecorderProtocol,
        actor: str,
        project: str,
        action_id: DockerActionType,
        risk: RiskLevel,
        completed: list[str],
        failed_item: str,
        reason: str,
    ) -> DockerActionExecuteResponse:
        completed_key = "pulled_images" if action_id == "pull_stack" else "restarted_containers"
        failed_key = "failed_image" if action_id == "pull_stack" else "failed_container"
        audit_entry = await recorder.record(
            AuditRecordInput(
                plugin_id="docker_compose",
                actor=actor,
                action=f"docker.{action_id}",
                target=project,
                risk=risk,
                outcome="failed",
                reason=reason,
                metadata={"completed_count": len(completed), failed_key: failed_item},
            )
        )
        return DockerActionExecuteResponse(
            audit_id=audit_entry.id,
            action_id=action_id,
            target=project,
            status="failed",
            message=reason,
            details={
                completed_key: completed,
                failed_key: failed_item,
            },
        )

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        not_found_detail: str = "Docker resource not found",
        affect_health: bool = True,
    ) -> Any:
        client = self._require_configured()
        try:
            response = await client.request(method, path, params=params)
        except httpx.HTTPError as exc:
            if affect_health:
                self._healthy = False
            raise DockerServiceError(
                status.HTTP_502_BAD_GATEWAY,
                f"Docker Engine request failed ({type(exc).__name__})",
            ) from exc
        if response.status_code == status.HTTP_404_NOT_FOUND:
            raise DockerServiceError(status.HTTP_404_NOT_FOUND, not_found_detail)
        if not (200 <= response.status_code < 300):
            if affect_health:
                self._healthy = False
            raise DockerServiceError(
                status.HTTP_502_BAD_GATEWAY,
                f"Docker Engine returned upstream status {response.status_code}",
            )
        try:
            return response.json()
        except ValueError as exc:
            if affect_health:
                self._healthy = False
            raise DockerServiceError(
                status.HTTP_502_BAD_GATEWAY,
                "Docker Engine returned invalid JSON payload",
            ) from exc

    async def _request_bytes(
        self,
        client: BoundedClient,
        path: str,
        *,
        params: dict[str, str] | None = None,
        not_found_detail: str = "Docker resource not found",
    ) -> bytes:
        try:
            response = await client.get(path, params=params, headers={"Accept": "*/*"})
        except httpx.HTTPError as exc:
            self._healthy = False
            raise DockerServiceError(
                status.HTTP_502_BAD_GATEWAY,
                f"Docker Engine log request failed ({type(exc).__name__})",
            ) from exc
        if response.status_code == status.HTTP_404_NOT_FOUND:
            raise DockerServiceError(status.HTTP_404_NOT_FOUND, not_found_detail)
        if not (200 <= response.status_code < 300):
            self._healthy = False
            raise DockerServiceError(
                status.HTTP_502_BAD_GATEWAY,
                f"Docker Engine returned upstream status {response.status_code}",
            )
        return response.content


class DockerInventoryCapability:
    """Read-only capability facade exposed as docker.inventory."""

    def __init__(self, service: DockerComposeService) -> None:
        self._service = service

    async def get_summary(self) -> DockerSummaryResponse:
        return await self._service.get_summary()

    async def list_stacks(self) -> DockerStacksResponse:
        return await self._service.list_stacks()

    async def list_containers(self, *, project: str | None = None) -> DockerContainersResponse:
        return await self._service.list_containers(project=project)

    async def get_container_detail(self, container_id: str) -> DockerContainerDetailResponse:
        return await self._service.get_container_detail(container_id)

    async def get_stack_diff(self, project: str) -> DockerStackDiffResponse:
        return await self._service.get_stack_diff(project)


class DockerLogsCapability:
    """Read-only capability facade exposed as docker.logs."""

    def __init__(self, service: DockerComposeService) -> None:
        self._service = service

    async def get_logs(
        self,
        container_id: str,
        *,
        tail: int = 200,
        timestamps: bool = True,
    ) -> DockerLogsResponse:
        return await self._service.get_logs(container_id, tail=tail, timestamps=timestamps)


class DockerActionsCapability:
    """Guarded mutation capability facade exposed as docker.actions."""

    def __init__(self, service: DockerComposeService) -> None:
        self._service = service

    async def preview_action(
        self,
        *,
        req: DockerActionPreviewRequest,
        actor: str,
        actor_role: str = "admin",
        plugin: object,
    ) -> DockerActionPreviewResponse:
        return await self._service.preview_action(
            req=req,
            actor=actor,
            actor_role=actor_role,
            plugin=plugin,
        )

    async def execute_action(
        self,
        *,
        token: str,
        actor: str,
        actor_role: str = "admin",
        plugin: object,
    ) -> DockerActionExecuteResponse:
        return await self._service.execute_action(
            token=token,
            actor=actor,
            actor_role=actor_role,
            plugin=plugin,
        )
