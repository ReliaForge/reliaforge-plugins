"""Proxmox VE inventory, telemetry, task log, syslog, and guarded action service."""

from __future__ import annotations

import asyncio
import contextlib
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx

from reliaforge_plugins._shared.audit import AuditRecorderProtocol, AuditRecordInput
from reliaforge_plugins._shared.guards import require_audit_recorder
from reliaforge_plugins._shared.intents import IntentStore, RiskLevel

from .client import (
    ProxmoxClient,
    ProxmoxError,
    ProxmoxNotConfiguredError,
    ProxmoxUpstreamError,
    ProxmoxValidationError,
)
from .models import (
    GuestKind,
    ProxmoxActionExecuteResponse,
    ProxmoxActionId,
    ProxmoxActionPreviewResponse,
    ProxmoxClusterGuest,
    ProxmoxGuestItem,
    ProxmoxGuestsResponse,
    ProxmoxHealthSnapshot,
    ProxmoxLogLine,
    ProxmoxNodeItem,
    ProxmoxOverviewCounts,
    ProxmoxOverviewResponse,
    ProxmoxRrdPoint,
    ProxmoxRrdResponse,
    ProxmoxStorageItem,
    ProxmoxStorageResponse,
    ProxmoxSyslogResponse,
    ProxmoxTaskItem,
    ProxmoxTaskLogResponse,
    ProxmoxTasksResponse,
    RrdTimeframe,
)
from .settings import ProxmoxSettings

_NODE_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_UPID_PATTERN = re.compile(r"^[A-Za-z0-9:._@!-]{1,256}$")


class ProxmoxPolicyError(PermissionError):
    """Raised when read_only or VMID allowlists reject an operation."""


class ProxmoxAuditUnavailableError(RuntimeError):
    """Raised when fail-closed audit persistence fails before upstream mutation."""


@dataclass(frozen=True)
class _PendingProxmoxAction:
    action_id: ProxmoxActionId
    payload: dict[str, Any]
    expires_at: float


def validate_node_name(node: str) -> str:
    """Validate a Proxmox node identifier against path traversal."""

    cleaned = node.strip()
    if _NODE_PATTERN.fullmatch(cleaned) is None or ".." in cleaned:
        raise ProxmoxValidationError("invalid proxmox node name")
    return cleaned


def validate_upid(upid: str) -> str:
    """Validate a Proxmox UPID task identifier."""

    cleaned = upid.strip()
    if _UPID_PATTERN.fullmatch(cleaned) is None or ".." in cleaned:
        raise ProxmoxValidationError("invalid proxmox task UPID")
    return cleaned


def _as_float(value: object, default: float = 0.0) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        parsed = float(value)
        return parsed if math.isfinite(parsed) else default
    if isinstance(value, str):
        try:
            parsed = float(value)
            return parsed if math.isfinite(parsed) else default
        except ValueError:
            return default
    return default


def _as_int(value: object, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if math.isfinite(value) else default
    if isinstance(value, str):
        try:
            return int(float(value))
        except ValueError:
            return default
    return default


def _parse_tags(raw: object) -> list[str]:
    if not isinstance(raw, str) or not raw.strip():
        return []
    tokens = re.split(r"[;,]", raw)
    return [token.strip() for token in tokens if token.strip()]


def _guest_allowed_actions(
    settings: ProxmoxSettings,
    vmid: int,
    status_text: str,
) -> list[str]:
    if settings.read_only or vmid not in settings.allowed_action_vmids:
        return []
    normalized = status_text.lower()
    if normalized == "running":
        return ["shutdown", "reboot", "stop"]
    if normalized == "stopped":
        return ["start"]
    return ["start", "shutdown", "reboot", "stop"]


def _guest_console_url(settings: ProxmoxSettings, kind: GuestKind, vmid: int) -> str | None:
    base = settings.effective_console_web_url()
    if not base:
        return None
    return f"{base}/#v1:0:={kind}/{vmid}"


def _build_guest_item(
    raw: Mapping[str, Any],
    *,
    kind: GuestKind,
    settings: ProxmoxSettings,
) -> ProxmoxGuestItem:
    vmid = _as_int(raw.get("vmid"))
    status_text = str(raw.get("status") or "unknown")
    return ProxmoxGuestItem(
        vmid=vmid,
        kind=kind,
        name=str(raw.get("name") or f"{kind}-{vmid}"),
        status=status_text,
        cpu_ratio=round(_as_float(raw.get("cpu")), 6),
        cpus=_as_int(raw.get("cpus") or raw.get("maxcpu")),
        mem_used_bytes=_as_int(raw.get("mem")),
        mem_total_bytes=_as_int(raw.get("maxmem")),
        disk_used_bytes=_as_int(raw.get("disk")),
        disk_total_bytes=_as_int(raw.get("maxdisk")),
        uptime_seconds=_as_int(raw.get("uptime")),
        tags=_parse_tags(raw.get("tags")),
        allowed_actions=_guest_allowed_actions(settings, vmid, status_text),
        terminal_available=(
            kind == "lxc" and settings.enable_terminal and vmid in settings.allowed_terminal_vmids
        ),
        console_url=_guest_console_url(settings, kind, vmid),
    )


def _map_rrd_points(raw_points: object) -> list[ProxmoxRrdPoint]:
    if not isinstance(raw_points, list):
        return []
    points: list[ProxmoxRrdPoint] = []
    for item in raw_points:
        if not isinstance(item, Mapping):
            continue
        ts = _as_int(item.get("time"))
        if ts <= 0:
            continue
        points.append(
            ProxmoxRrdPoint(
                time=ts,
                cpu_ratio=round(_as_float(item.get("cpu")), 6),
                mem_used_bytes=_as_int(item.get("memused") or item.get("mem")),
                mem_total_bytes=_as_int(item.get("memtotal") or item.get("maxmem")),
                netin_bps=round(_as_float(item.get("netin")), 2),
                netout_bps=round(_as_float(item.get("netout")), 2),
            )
        )
    return points


def _map_log_lines(raw_lines: object) -> list[ProxmoxLogLine]:
    if not isinstance(raw_lines, list):
        return []
    lines: list[ProxmoxLogLine] = []
    for index, item in enumerate(raw_lines, start=1):
        if isinstance(item, Mapping):
            lines.append(
                ProxmoxLogLine(
                    n=_as_int(item.get("n"), index),
                    t=str(item.get("t") or ""),
                )
            )
    return lines


class ProxmoxService:
    """Core Proxmox VE service owning the HTTP client, health snapshot, and IntentStore."""

    def __init__(
        self,
        plugin: object,
        settings: ProxmoxSettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._plugin = plugin
        self._settings = settings
        self._client: ProxmoxClient | None = (
            ProxmoxClient(settings, transport=transport) if settings.is_configured else None
        )
        self._intent_store = IntentStore(ttl_seconds=60.0)
        self._pending_actions: dict[str, _PendingProxmoxAction] = {}
        self._snapshot = ProxmoxHealthSnapshot(configured=settings.is_configured)
        self._poll_task: asyncio.Task[None] | None = None

    @property
    def settings(self) -> ProxmoxSettings:
        return self._settings

    @property
    def is_configured(self) -> bool:
        return self._client is not None

    @property
    def health_snapshot(self) -> ProxmoxHealthSnapshot:
        return self._snapshot

    @property
    def client(self) -> ProxmoxClient:
        if self._client is None:
            raise ProxmoxNotConfiguredError("Proxmox plugin is not configured")
        return self._client

    def start_polling(self) -> None:
        """Start the background health poller when Proxmox credentials are configured."""

        if not self.is_configured or self._poll_task is not None:
            return
        self._poll_task = asyncio.create_task(self._poll_loop(), name="proxmox-health-poller")

    async def stop(self) -> None:
        """Cancel polling, discard pending intents, and close the HTTP client."""

        task = self._poll_task
        self._poll_task = None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._intent_store.clear()
        self._pending_actions.clear()
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def refresh_health(self) -> ProxmoxHealthSnapshot:
        """Poll Proxmox nodes once and update the side-effect-free health snapshot."""

        if self._client is None:
            self._snapshot = ProxmoxHealthSnapshot(configured=False)
            return self._snapshot
        try:
            raw_nodes = await self._client.get_data("/nodes")
            nodes_online = (
                sum(
                    1
                    for item in raw_nodes
                    if isinstance(item, Mapping) and str(item.get("status") or "") == "online"
                )
                if isinstance(raw_nodes, list)
                else 0
            )
            self._snapshot = ProxmoxHealthSnapshot(
                configured=True,
                nodes_online=nodes_online,
                last_poll_ok=True,
            )
        except ProxmoxUpstreamError:
            self._snapshot = ProxmoxHealthSnapshot(
                configured=True,
                nodes_online=self._snapshot.nodes_online,
                last_poll_ok=False,
            )
        return self._snapshot

    async def _poll_loop(self) -> None:
        while True:
            await self.refresh_health()
            await asyncio.sleep(self._settings.poll_interval_seconds)

    async def get_overview(self) -> ProxmoxOverviewResponse:
        """Return cluster nodes and QEMU/LXC counts."""

        if self._client is None:
            return ProxmoxOverviewResponse(
                configured=False,
                read_only=self._settings.read_only,
                console_web_url=self._settings.effective_console_web_url(),
                nodes=[],
                counts=ProxmoxOverviewCounts(
                    vms_running=0,
                    vms_total=0,
                    lxcs_running=0,
                    lxcs_total=0,
                ),
            )

        raw_nodes, raw_resources = await asyncio.gather(
            self._client.get_data("/nodes"),
            self._client.get_data("/cluster/resources", params={"type": "vm"}),
        )
        nodes = await self._build_node_items(raw_nodes)
        counts = self._count_cluster_guests(raw_resources)
        return ProxmoxOverviewResponse(
            configured=True,
            read_only=self._settings.read_only,
            console_web_url=self._settings.effective_console_web_url(),
            nodes=nodes,
            counts=counts,
        )

    async def _build_node_items(self, raw_nodes: object) -> list[ProxmoxNodeItem]:
        if not isinstance(raw_nodes, list):
            return []
        node_dicts = [dict(item) for item in raw_nodes if isinstance(item, Mapping)]
        versions = await asyncio.gather(
            *(self._resolve_node_version(item) for item in node_dicts),
        )
        items: list[ProxmoxNodeItem] = []
        for item, version in zip(node_dicts, versions, strict=True):
            items.append(
                ProxmoxNodeItem(
                    node=str(item.get("node") or ""),
                    status=str(item.get("status") or "unknown"),
                    cpu_ratio=round(_as_float(item.get("cpu")), 6),
                    max_cpu=_as_int(item.get("maxcpu")),
                    mem_used_bytes=_as_int(item.get("mem")),
                    mem_total_bytes=_as_int(item.get("maxmem")),
                    uptime_seconds=_as_int(item.get("uptime")),
                    pve_version=version,
                )
            )
        return sorted(items, key=lambda entry: entry.node)

    async def _resolve_node_version(self, item: Mapping[str, Any]) -> str:
        inline_version = item.get("pveversion")
        if isinstance(inline_version, str) and inline_version.strip():
            return inline_version.strip()
        node_name = str(item.get("node") or "").strip()
        if not node_name or str(item.get("status") or "") != "online" or self._client is None:
            return ""
        try:
            validated = validate_node_name(node_name)
            data = await self._client.get_data(f"/nodes/{validated}/version")
        except (ProxmoxUpstreamError, ProxmoxValidationError):
            return ""
        if isinstance(data, Mapping):
            return str(data.get("version") or "")
        return ""

    @staticmethod
    def _count_cluster_guests(raw_resources: object) -> ProxmoxOverviewCounts:
        if not isinstance(raw_resources, list):
            return ProxmoxOverviewCounts(vms_running=0, vms_total=0, lxcs_running=0, lxcs_total=0)
        vms_running = vms_total = lxcs_running = lxcs_total = 0
        for item in raw_resources:
            if not isinstance(item, Mapping):
                continue
            kind = str(item.get("type") or "")
            running = str(item.get("status") or "").lower() == "running"
            if kind == "qemu":
                vms_total += 1
                vms_running += int(running)
            elif kind == "lxc":
                lxcs_total += 1
                lxcs_running += int(running)
        return ProxmoxOverviewCounts(
            vms_running=vms_running,
            vms_total=vms_total,
            lxcs_running=lxcs_running,
            lxcs_total=lxcs_total,
        )

    async def list_all_guests(self) -> list[ProxmoxClusterGuest]:
        """Return all cluster QEMU and LXC guests with node association."""

        if self._client is None:
            return []
        raw_resources = await self._client.get_data("/cluster/resources", params={"type": "vm"})
        if not isinstance(raw_resources, list):
            return []
        guests: list[ProxmoxClusterGuest] = []
        for item in raw_resources:
            if not isinstance(item, Mapping):
                continue
            raw_kind = str(item.get("type") or "")
            if raw_kind not in {"qemu", "lxc"}:
                continue
            kind: GuestKind = "qemu" if raw_kind == "qemu" else "lxc"
            base = _build_guest_item(item, kind=kind, settings=self._settings)
            guests.append(
                ProxmoxClusterGuest(
                    **base.model_dump(),
                    node=str(item.get("node") or ""),
                )
            )
        return sorted(guests, key=lambda guest: guest.vmid)

    async def get_node_guests(self, node: str) -> ProxmoxGuestsResponse:
        """List QEMU VMs and LXC containers hosted on one node."""

        safe_node = validate_node_name(node)
        client = self.client
        raw_qemu, raw_lxc = await asyncio.gather(
            client.get_data(f"/nodes/{safe_node}/qemu"),
            client.get_data(f"/nodes/{safe_node}/lxc"),
        )
        guests: list[ProxmoxGuestItem] = []
        if isinstance(raw_qemu, list):
            guests.extend(
                _build_guest_item(item, kind="qemu", settings=self._settings)
                for item in raw_qemu
                if isinstance(item, Mapping)
            )
        if isinstance(raw_lxc, list):
            guests.extend(
                _build_guest_item(item, kind="lxc", settings=self._settings)
                for item in raw_lxc
                if isinstance(item, Mapping)
            )
        guests.sort(key=lambda guest: guest.vmid)
        return ProxmoxGuestsResponse(node=safe_node, guests=guests)

    async def get_node_storage(self, node: str) -> ProxmoxStorageResponse:
        """List storage pools and capacity usage for one node."""

        safe_node = validate_node_name(node)
        raw_storages = await self.client.get_data(f"/nodes/{safe_node}/storage")
        storages: list[ProxmoxStorageItem] = []
        if isinstance(raw_storages, list):
            for item in raw_storages:
                if not isinstance(item, Mapping):
                    continue
                used = _as_int(item.get("used"))
                total = _as_int(item.get("total"))
                avail = _as_int(item.get("avail"))
                used_fraction = round(used / total, 4) if total > 0 else 0.0
                storages.append(
                    ProxmoxStorageItem(
                        storage=str(item.get("storage") or ""),
                        type=str(item.get("type") or "unknown"),
                        active=bool(item.get("active", item.get("enabled", 1))),
                        used_bytes=used,
                        total_bytes=total,
                        avail_bytes=avail,
                        used_fraction=used_fraction,
                    )
                )
        storages.sort(key=lambda item: item.storage)
        return ProxmoxStorageResponse(node=safe_node, storages=storages)

    async def get_node_rrd(self, node: str, timeframe: RrdTimeframe) -> ProxmoxRrdResponse:
        """Fetch node-level RRD telemetry points."""

        safe_node = validate_node_name(node)
        raw_points = await self.client.get_data(
            f"/nodes/{safe_node}/rrddata",
            params={"timeframe": timeframe},
        )
        return ProxmoxRrdResponse(timeframe=timeframe, points=_map_rrd_points(raw_points))

    async def get_guest_rrd(
        self,
        node: str,
        kind: GuestKind,
        vmid: int,
        timeframe: RrdTimeframe,
    ) -> ProxmoxRrdResponse:
        """Fetch guest-level RRD telemetry points."""

        safe_node = validate_node_name(node)
        raw_points = await self.client.get_data(
            f"/nodes/{safe_node}/{kind}/{vmid}/rrddata",
            params={"timeframe": timeframe},
        )
        return ProxmoxRrdResponse(timeframe=timeframe, points=_map_rrd_points(raw_points))

    async def get_node_tasks(self, node: str, limit: int = 50) -> ProxmoxTasksResponse:
        """Fetch recent Proxmox tasks on one node."""

        safe_node = validate_node_name(node)
        raw_tasks = await self.client.get_data(
            f"/nodes/{safe_node}/tasks",
            params={"limit": limit},
        )
        tasks: list[ProxmoxTaskItem] = []
        if isinstance(raw_tasks, list):
            for item in raw_tasks:
                if not isinstance(item, Mapping):
                    continue
                endtime_raw = item.get("endtime")
                endtime = _as_int(endtime_raw) if endtime_raw is not None else None
                status_str = str(item.get("status") or "")
                is_running = endtime is None and status_str in {"", "running"}
                state: str = "running" if is_running else "stopped"
                raw_vmid = item.get("id") if item.get("id") is not None else item.get("vmid")
                vmid_str = str(raw_vmid) if raw_vmid not in (None, "") else None
                tasks.append(
                    ProxmoxTaskItem(
                        upid=str(item.get("upid") or ""),
                        type=str(item.get("type") or ""),
                        status=status_str or ("running" if state == "running" else "OK"),
                        state="running" if state == "running" else "stopped",
                        user=str(item.get("user") or ""),
                        starttime=_as_int(item.get("starttime")),
                        endtime=endtime,
                        vmid=vmid_str,
                    )
                )
        return ProxmoxTasksResponse(node=safe_node, tasks=tasks)

    async def get_task_log(self, node: str, upid: str) -> ProxmoxTaskLogResponse:
        """Fetch status and log lines for a single Proxmox UPID task."""

        safe_node = validate_node_name(node)
        safe_upid = validate_upid(upid)
        raw_status, raw_lines = await asyncio.gather(
            self.client.get_data(f"/nodes/{safe_node}/tasks/{safe_upid}/status"),
            self.client.get_data(
                f"/nodes/{safe_node}/tasks/{safe_upid}/log",
                params={"limit": 500},
            ),
        )
        status_map = raw_status if isinstance(raw_status, Mapping) else {}
        raw_state = str(status_map.get("status") or "stopped").lower()
        state = "running" if raw_state == "running" else "stopped"
        exitstatus = (
            str(status_map["exitstatus"]) if status_map.get("exitstatus") is not None else None
        )
        return ProxmoxTaskLogResponse(
            upid=safe_upid,
            state=state,
            exitstatus=exitstatus,
            lines=_map_log_lines(raw_lines),
        )

    async def get_node_syslog(self, node: str, limit: int = 200) -> ProxmoxSyslogResponse:
        """Fetch recent node syslog entries."""

        safe_node = validate_node_name(node)
        raw_lines = await self.client.get_data(
            f"/nodes/{safe_node}/syslog",
            params={"limit": limit},
        )
        return ProxmoxSyslogResponse(node=safe_node, lines=_map_log_lines(raw_lines))

    async def create_lxc_termproxy(self, node: str, vmid: int) -> dict[str, Any]:
        """Request an upstream Proxmox termproxy ticket for an LXC container."""

        safe_node = validate_node_name(node)
        data = await self.client.post_data(f"/nodes/{safe_node}/lxc/{vmid}/termproxy")
        if not isinstance(data, Mapping):
            raise ProxmoxUpstreamError(
                "Proxmox termproxy returned invalid payload",
                status_code=502,
            )
        return dict(data)

    async def preview_action(
        self,
        *,
        actor: str,
        node: str,
        kind: GuestKind,
        vmid: int,
        action: ProxmoxActionId,
    ) -> ProxmoxActionPreviewResponse:
        """Validate policy and fail-closed audit, then issue a single-use intent."""

        safe_node = validate_node_name(node)
        target = f"{safe_node}/{kind}/{vmid}"
        if len(target) > 256:
            raise ProxmoxValidationError("audit target exceeds maximum length")
        self._ensure_configured_and_writable()
        recorder = self._require_recorder()
        await self._enforce_vmid_allowlist(
            recorder=recorder,
            actor=actor,
            action_id=action,
            target=target,
            vmid=vmid,
        )

        risk = RiskLevel.SENSITIVE if action == "stop" else RiskLevel.REVERSIBLE
        warnings = (
            ["Hard power-off (stop) may cause data loss if guest OS has unsaved buffers."]
            if action == "stop"
            else []
        )
        payload: dict[str, Any] = {
            "node": safe_node,
            "kind": kind,
            "vmid": vmid,
            "action": action,
        }
        self._prune_pending_actions()
        intent = self._intent_store.issue(
            actor=actor,
            plugin_id="proxmox",
            action_id=action,
            target=target,
            risk=risk,
            payload=payload,
        )
        self._pending_actions[intent.token] = _PendingProxmoxAction(
            action_id=action,
            payload=payload,
            expires_at=intent.expires_at,
        )
        return ProxmoxActionPreviewResponse(
            token=intent.token,
            action_id=action,
            target=target,
            risk=risk,
            summary=f"{action} {kind} {vmid} on {safe_node}",
            warnings=warnings,
            expires_at=intent.expires_at_utc,
        )

    async def execute_action(
        self,
        *,
        actor: str,
        node: str,
        kind: GuestKind,
        vmid: int,
        token: str,
    ) -> ProxmoxActionExecuteResponse:
        """Consume a single-use intent, re-verify allowlist, execute upstream, and audit."""

        safe_node = validate_node_name(node)
        target = f"{safe_node}/{kind}/{vmid}"
        if len(target) > 256:
            raise ProxmoxValidationError("audit target exceeds maximum length")
        self._ensure_configured_and_writable()
        recorder = self._require_recorder()

        pending = self._pending_actions.pop(token, None)
        action_id = pending.action_id if pending is not None else "unknown"
        payload = pending.payload if pending is not None else None
        intent = self._intent_store.consume(
            token,
            actor=actor,
            plugin_id="proxmox",
            action_id=action_id,
            target=target,
            payload=payload,
        )
        await self._enforce_vmid_allowlist(
            recorder=recorder,
            actor=actor,
            action_id=intent.action_id,
            target=target,
            vmid=vmid,
        )

        try:
            await recorder.record(
                AuditRecordInput(
                    plugin_id="proxmox",
                    actor=actor,
                    action=intent.action_id,
                    target=target,
                    risk=intent.risk,
                    outcome="started",
                    reason=f"Starting {intent.action_id} on {target}",
                    metadata={"node": safe_node, "kind": kind, "vmid": vmid},
                )
            )
        except Exception as exc:
            raise ProxmoxAuditUnavailableError("audit_unavailable") from exc

        try:
            raw_upid = await self.client.post_data(
                f"/nodes/{safe_node}/{kind}/{vmid}/status/{intent.action_id}"
            )
        except ProxmoxError as exc:
            await recorder.record(
                AuditRecordInput(
                    plugin_id="proxmox",
                    actor=actor,
                    action=intent.action_id,
                    target=target,
                    risk=intent.risk,
                    outcome="failed",
                    reason=str(exc),
                    metadata={"node": safe_node, "kind": kind, "vmid": vmid},
                )
            )
            raise

        upid = str(raw_upid or "")
        audit_entry = await recorder.record(
            AuditRecordInput(
                plugin_id="proxmox",
                actor=actor,
                action=intent.action_id,
                target=target,
                risk=intent.risk,
                outcome="succeeded",
                reason=f"Executed {intent.action_id} on {target}",
                metadata={"node": safe_node, "kind": kind, "vmid": vmid, "upid": upid},
            )
        )
        return ProxmoxActionExecuteResponse(
            audit_id=audit_entry.id,
            action_id=intent.action_id,
            target=target,
            status="succeeded",
            message=f"{intent.action_id} initiated on {target}",
            details={"upid": upid},
        )

    def _ensure_configured_and_writable(self) -> None:
        if not self.is_configured:
            raise ProxmoxNotConfiguredError("Proxmox plugin is not configured")
        if self._settings.read_only:
            raise ProxmoxPolicyError("Proxmox plugin is in read-only mode")

    def _require_recorder(self) -> AuditRecorderProtocol:
        recorder = require_audit_recorder(self._plugin, self._settings.read_only)
        assert recorder is not None
        return recorder

    async def _enforce_vmid_allowlist(
        self,
        *,
        recorder: AuditRecorderProtocol,
        actor: str,
        action_id: str,
        target: str,
        vmid: int,
    ) -> None:
        if vmid in self._settings.allowed_action_vmids:
            return
        await recorder.record(
            AuditRecordInput(
                plugin_id="proxmox",
                actor=actor,
                action=action_id,
                target=target,
                risk=RiskLevel.SENSITIVE,
                outcome="denied",
                reason=f"VMID {vmid} is not in allowed_action_vmids",
                metadata={"vmid": vmid},
            )
        )
        raise ProxmoxPolicyError(f"VMID {vmid} is not in allowed_action_vmids")

    def _prune_pending_actions(self) -> None:
        expired_tokens = [
            key
            for key, item in self._pending_actions.items()
            if item.expires_at <= self._intent_store._clock()
        ]
        for key in expired_tokens:
            del self._pending_actions[key]


class ProxmoxInventoryCapability:
    """Read-only capability facade exposed as proxmox.inventory."""

    def __init__(self, service: ProxmoxService) -> None:
        self._service = service

    async def get_overview(self) -> ProxmoxOverviewResponse:
        return await self._service.get_overview()

    async def list_all_guests(self) -> list[ProxmoxClusterGuest]:
        return await self._service.list_all_guests()

    async def get_node_guests(self, node: str) -> ProxmoxGuestsResponse:
        return await self._service.get_node_guests(node)

    async def get_node_storage(self, node: str) -> ProxmoxStorageResponse:
        return await self._service.get_node_storage(node)


class ProxmoxTasksCapability:
    """Read-only capability facade exposed as proxmox.tasks."""

    def __init__(self, service: ProxmoxService) -> None:
        self._service = service

    async def get_node_tasks(self, node: str, limit: int = 50) -> ProxmoxTasksResponse:
        return await self._service.get_node_tasks(node, limit=limit)

    async def get_task_log(self, node: str, upid: str) -> ProxmoxTaskLogResponse:
        return await self._service.get_task_log(node, upid)

    async def get_node_syslog(self, node: str, limit: int = 200) -> ProxmoxSyslogResponse:
        return await self._service.get_node_syslog(node, limit=limit)


class ProxmoxActionsCapability:
    """Guarded lifecycle actions capability facade exposed as proxmox.actions."""

    def __init__(self, service: ProxmoxService) -> None:
        self._service = service

    async def preview_action(
        self,
        *,
        actor: str,
        node: str,
        kind: GuestKind,
        vmid: int,
        action: ProxmoxActionId,
    ) -> ProxmoxActionPreviewResponse:
        return await self._service.preview_action(
            actor=actor,
            node=node,
            kind=kind,
            vmid=vmid,
            action=action,
        )

    async def execute_action(
        self,
        *,
        actor: str,
        node: str,
        kind: GuestKind,
        vmid: int,
        token: str,
    ) -> ProxmoxActionExecuteResponse:
        return await self._service.execute_action(
            actor=actor,
            node=node,
            kind=kind,
            vmid=vmid,
            token=token,
        )
