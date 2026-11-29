"""Single-file schema-driven runbook plugin for backup verification and SLA audits."""

from __future__ import annotations

import asyncio
import hashlib
import re
import time
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any, Protocol, TypedDict, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, field_validator
from reliaforge.plugins.contract import BasePlugin, HealthStatus, PluginHealth, PluginManifest
from reliaforge.runbooks import (
    RunbookContext,
    RunbookLogLevel,
    RunbookPreviewDetails,
    RunbookRegistry,
    create_runbook_router,
)

_SHA256_LINE_RE = re.compile(r"^([0-9a-fA-F]{64})\s+\*?(.+)$")


@runtime_checkable
class ProxmoxBackupInventoryProtocol(Protocol):
    """Caller-owned interface for proxmox.inventory backup SLA listings."""

    async def list_all_backups(self, *, stale_hours: int = 48) -> list[Any]: ...


def _validate_safe_dir(value: str) -> str:
    cleaned = value.strip()
    if not cleaned or "\x00" in cleaned:
        raise ValueError("backup_dir must be a non-empty directory path")
    posix_parts = PurePosixPath(cleaned.replace("\\", "/")).parts
    if ".." in posix_parts or ".." in Path(cleaned).parts:
        raise ValueError("backup_dir must not contain '..' path traversal")
    return cleaned


def _validate_safe_pattern(value: str) -> str:
    cleaned = value.strip()
    if not cleaned or "\x00" in cleaned or "/" in cleaned or "\\" in cleaned or ".." in cleaned:
        raise ValueError("pattern must be a filename glob without path separators or '..'")
    return cleaned


def _validate_safe_filename(value: str, *, field_name: str = "checksum_file") -> str:
    cleaned = value.strip()
    if not cleaned or "\x00" in cleaned or "/" in cleaned or "\\" in cleaned or ".." in cleaned:
        raise ValueError(f"{field_name} must be a filename inside backup_dir")
    if Path(cleaned).is_absolute():
        raise ValueError(f"{field_name} must be a relative filename")
    return cleaned


def _validate_optional_node(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if any(ch.isspace() for ch in cleaned) or "/" in cleaned or "\\" in cleaned or ".." in cleaned:
        raise ValueError("node must be a plain Proxmox node identifier")
    return cleaned


def _resolve_contained_child(root: Path, relative_name: str) -> Path:
    cleaned = relative_name.strip()
    if not cleaned or "\x00" in cleaned or cleaned.startswith(("/", "\\")):
        raise ValueError("referenced path escapes backup_dir")
    posix_parts = PurePosixPath(cleaned.replace("\\", "/")).parts
    if ".." in posix_parts or Path(cleaned).is_absolute():
        raise ValueError("referenced path escapes backup_dir")
    candidate = (root / cleaned).resolve()
    if candidate == root or not candidate.is_relative_to(root):
        raise ValueError("referenced path escapes backup_dir")
    return candidate


def _list_matching_files(root: Path, pattern: str) -> tuple[list[Path], int]:
    matched: list[Path] = []
    skipped_unsafe = 0
    for item in root.glob(pattern):
        resolved = item.resolve()
        if not resolved.is_relative_to(root) or resolved == root:
            skipped_unsafe += 1
            continue
        if resolved.is_file():
            matched.append(resolved)
    matched.sort(key=lambda path: (path.stat().st_mtime_ns, path.name), reverse=True)
    return matched, skipped_unsafe


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(65536):
            digest.update(chunk)
    return digest.hexdigest()


class CheckFreshnessParams(BaseModel):
    """Parameters for checking backup recency and minimum artifact size."""

    model_config = ConfigDict(extra="forbid")

    backup_dir: str = Field(
        min_length=1,
        max_length=512,
        title="Backup Directory",
        description="Local directory holding backup files.",
        json_schema_extra={
            "title_zh": "备份目录",
            "description_zh": "存放本地备份文件的目录路径。",
            "placeholder": "/var/backups/reliaforge",
            "placeholder_zh": "/var/backups/reliaforge",
        },
    )
    pattern: str = Field(
        default="*",
        min_length=1,
        max_length=128,
        title="File Pattern",
        description="Filename glob pattern inside backup_dir.",
        json_schema_extra={
            "title_zh": "文件名通配符",
            "description_zh": "备份目录内用于匹配文件名的通配符模式 (如 *.tar.gz)。",
        },
    )
    max_age_hours: float = Field(
        default=24.0,
        gt=0.0,
        le=8760.0,
        title="Max Age (hours)",
        description="Maximum allowed age in hours for the newest backup file.",
        json_schema_extra={
            "title_zh": "最大允许间隔 (小时)",
            "description_zh": "最新备份文件允许的最大距今小时数。",
        },
    )
    min_size_bytes: int = Field(
        default=1,
        ge=0,
        le=1_000_000_000_000,
        title="Min Size (bytes)",
        description="Minimum required size in bytes for the newest backup file.",
        json_schema_extra={
            "title_zh": "最小文件大小 (字节)",
            "description_zh": "最新备份文件所需满足的最小字节数。",
        },
    )

    @field_validator("backup_dir")
    @classmethod
    def validate_dir(cls, value: str) -> str:
        return _validate_safe_dir(value)

    @field_validator("pattern")
    @classmethod
    def validate_pattern(cls, value: str) -> str:
        return _validate_safe_pattern(value)


class VerifyChecksumsParams(BaseModel):
    """Parameters for verifying SHA-256 checksums against a manifest file."""

    model_config = ConfigDict(extra="forbid")

    backup_dir: str = Field(
        min_length=1,
        max_length=512,
        title="Backup Directory",
        description="Local backup directory containing files and checksum manifest.",
        json_schema_extra={
            "title_zh": "备份目录",
            "description_zh": "包含备份文件及校验清单的本地目录路径。",
            "placeholder": "/var/backups/reliaforge",
            "placeholder_zh": "/var/backups/reliaforge",
        },
    )
    checksum_file: str = Field(
        default="SHA256SUMS",
        min_length=1,
        max_length=256,
        title="Checksum Manifest File",
        description="Checksum manifest filename inside backup_dir.",
        json_schema_extra={
            "title_zh": "校验清单文件名",
            "description_zh": "位于备份目录内的 SHA-256 校验清单文件名。",
        },
    )

    @field_validator("backup_dir")
    @classmethod
    def validate_dir(cls, value: str) -> str:
        return _validate_safe_dir(value)

    @field_validator("checksum_file")
    @classmethod
    def validate_checksum_file(cls, value: str) -> str:
        return _validate_safe_filename(value)


class ChecksumAuditParams(BaseModel):
    """Parameters for auditing SHA-256 digests, sizes, and ages in backup_dir."""

    model_config = ConfigDict(extra="forbid")

    backup_dir: str = Field(
        min_length=1,
        max_length=512,
        title="Backup Directory",
        description="Local directory holding backup artifacts to hash and audit.",
        json_schema_extra={
            "title_zh": "备份目录",
            "description_zh": "要计算 SHA-256 校验和与新鲜度摘要的本地备份目录路径。",
            "placeholder": "/var/backups/reliaforge",
            "placeholder_zh": "/var/backups/reliaforge",
        },
    )
    pattern: str = Field(
        default="*",
        min_length=1,
        max_length=128,
        title="File Pattern",
        description="Filename glob pattern inside backup_dir.",
        json_schema_extra={
            "title_zh": "文件名通配符",
            "description_zh": "备份目录内用于筛选文件的通配符模式。",
        },
    )
    max_age_hours: float = Field(
        default=24.0,
        gt=0.0,
        le=8760.0,
        title="Freshness SLA (hours)",
        description="Threshold in hours used to mark audited files as fresh or stale.",
        json_schema_extra={
            "title_zh": "新鲜度 SLA (小时)",
            "description_zh": "用于判定文件是否新鲜或已过期的最大小时数阈值。",
        },
    )
    max_files: int = Field(
        default=50,
        ge=1,
        le=500,
        title="Max Files",
        description="Maximum number of newest matching files to hash and summarize.",
        json_schema_extra={
            "title_zh": "最大审计文件数",
            "description_zh": "最多计算哈希并汇总的最新匹配文件数量。",
        },
    )

    @field_validator("backup_dir")
    @classmethod
    def validate_dir(cls, value: str) -> str:
        return _validate_safe_dir(value)

    @field_validator("pattern")
    @classmethod
    def validate_pattern(cls, value: str) -> str:
        return _validate_safe_pattern(value)


class ProxmoxSlaCheckParams(BaseModel):
    """Parameters for running a live Proxmox vzdump backup SLA audit."""

    model_config = ConfigDict(extra="forbid")

    stale_hours: int = Field(
        default=48,
        ge=1,
        le=8760,
        title="Stale Threshold (hours)",
        description="Maximum allowed hours since the last successful Proxmox vzdump backup.",
        json_schema_extra={
            "title_zh": "过期阈值 (小时)",
            "description_zh": "允许距上次成功 Proxmox vzdump 备份的最大小时数。",
        },
    )
    node: str | None = Field(
        default=None,
        max_length=64,
        title="Node Filter",
        description="Optional Proxmox node name to filter; leave blank to audit all nodes.",
        json_schema_extra={
            "title_zh": "节点过滤",
            "description_zh": "可选的 Proxmox 节点名称, 留空则检查集群全部节点。",
            "placeholder": "pve-01",
            "placeholder_zh": "pve-01",
        },
    )

    @field_validator("node")
    @classmethod
    def validate_node(cls, value: str | None) -> str | None:
        return _validate_optional_node(value)


def _preview_freshness(params: CheckFreshnessParams) -> RunbookPreviewDetails:
    return RunbookPreviewDetails(
        target=params.backup_dir,
        summary=f"Check newest '{params.pattern}' backup in {params.backup_dir}",
    )


def _preview_checksums(params: VerifyChecksumsParams) -> RunbookPreviewDetails:
    return RunbookPreviewDetails(
        target=params.backup_dir,
        summary=f"Verify SHA-256 checksums using {params.checksum_file} in {params.backup_dir}",
    )


def _preview_checksum_audit(params: ChecksumAuditParams) -> RunbookPreviewDetails:
    return RunbookPreviewDetails(
        target=params.backup_dir,
        summary=(
            f"Audit SHA-256 digests and freshness for '{params.pattern}' in {params.backup_dir}"
        ),
    )


def _preview_proxmox_sla(params: ProxmoxSlaCheckParams) -> RunbookPreviewDetails:
    target = params.node or "proxmox:all"
    return RunbookPreviewDetails(
        target=target,
        summary=f"Audit Proxmox vzdump backup SLA on {target} (stale_hours={params.stale_hours})",
    )


def _scan_freshness_sync(params: CheckFreshnessParams) -> dict[str, object]:
    root = Path(params.backup_dir).resolve()
    if not root.is_dir():
        return {
            "status": "missing",
            "backup_dir": str(root),
            "pattern": params.pattern,
            "matched_count": 0,
            "newest_file": None,
            "size_bytes": None,
            "age_hours": None,
            "summary": "Backup directory does not exist",
        }

    files, _ = _list_matching_files(root, params.pattern)
    if not files:
        return {
            "status": "missing",
            "backup_dir": str(root),
            "pattern": params.pattern,
            "matched_count": 0,
            "newest_file": None,
            "size_bytes": None,
            "age_hours": None,
            "summary": f"No backup files matched '{params.pattern}'",
        }

    newest = files[0]
    stat = newest.stat()
    age_hours = round(max(0.0, (time.time() - stat.st_mtime) / 3600.0), 3)
    if stat.st_size < params.min_size_bytes:
        status = "too_small"
        summary = f"Newest backup {newest.name} is {stat.st_size}B (< {params.min_size_bytes}B)"
    elif age_hours > params.max_age_hours:
        status = "stale"
        summary = f"Newest backup {newest.name} is stale ({age_hours}h > {params.max_age_hours}h)"
    else:
        status = "fresh"
        summary = f"Newest backup {newest.name} is fresh ({age_hours}h, {stat.st_size}B)"

    return {
        "status": status,
        "backup_dir": str(root),
        "pattern": params.pattern,
        "matched_count": len(files),
        "newest_file": newest.name,
        "size_bytes": stat.st_size,
        "age_hours": age_hours,
        "max_age_hours": params.max_age_hours,
        "min_size_bytes": params.min_size_bytes,
        "summary": summary,
    }


def _parse_checksum_entries(manifest_path: Path) -> list[tuple[str, str]]:
    entries: list[tuple[str, str]] = []
    for line_no, raw_line in enumerate(
        manifest_path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = _SHA256_LINE_RE.fullmatch(stripped)
        if match is None:
            raise ValueError(f"invalid SHA256SUMS line at line {line_no}")
        entries.append((match.group(1).lower(), match.group(2).strip()))
    return entries


def _verify_checksums_sync(
    params: VerifyChecksumsParams,
    logs: list[tuple[RunbookLogLevel, str]],
) -> dict[str, object]:
    root = Path(params.backup_dir).resolve()
    if not root.is_dir():
        raise ValueError("backup_dir does not exist")
    manifest_path = _resolve_contained_child(root, params.checksum_file)
    if not manifest_path.is_file():
        raise ValueError("checksum_file does not exist")

    entries = _parse_checksum_entries(manifest_path)
    logs.append(("INFO", f"Loaded {len(entries)} checksum entries from {params.checksum_file}"))
    verified = 0
    mismatched_files: list[str] = []
    missing_files: list[str] = []
    for expected_hash, rel_name in entries:
        try:
            target = _resolve_contained_child(root, rel_name)
        except ValueError:
            logs.append(("ERROR", f"Rejected unsafe checksum path: {rel_name}"))
            raise
        if not target.is_file():
            missing_files.append(rel_name)
            logs.append(("WARNING", f"Missing backup file: {rel_name}"))
            continue
        actual_hash = _sha256_file(target)
        if actual_hash == expected_hash:
            verified += 1
            logs.append(("INFO", f"Verified SHA-256 for {rel_name}"))
        else:
            mismatched_files.append(rel_name)
            logs.append(("ERROR", f"SHA-256 mismatch for {rel_name}"))

    all_verified = bool(entries) and not mismatched_files and not missing_files
    summary = (
        f"Checksum verification: {verified} verified, "
        f"{len(mismatched_files)} mismatched, {len(missing_files)} missing"
    )
    return {
        "backup_dir": str(root),
        "checksum_file": params.checksum_file,
        "total": len(entries),
        "verified": verified,
        "mismatched": len(mismatched_files),
        "missing": len(missing_files),
        "mismatched_files": mismatched_files,
        "missing_files": missing_files,
        "all_verified": all_verified,
        "summary": summary,
    }


def _audit_checksums_sync(params: ChecksumAuditParams) -> dict[str, object]:
    root = Path(params.backup_dir).resolve()
    if not root.is_dir():
        return {
            "status": "missing",
            "backup_dir": str(root),
            "pattern": params.pattern,
            "total_matched": 0,
            "audited_count": 0,
            "fresh_count": 0,
            "stale_count": 0,
            "total_bytes": 0,
            "newest_file": None,
            "newest_age_hours": None,
            "skipped_unsafe_count": 0,
            "manifest_text": "",
            "files": [],
            "summary": "Backup directory does not exist",
        }

    files, skipped_unsafe = _list_matching_files(root, params.pattern)
    if not files:
        return {
            "status": "empty",
            "backup_dir": str(root),
            "pattern": params.pattern,
            "total_matched": 0,
            "audited_count": 0,
            "fresh_count": 0,
            "stale_count": 0,
            "total_bytes": 0,
            "newest_file": None,
            "newest_age_hours": None,
            "skipped_unsafe_count": skipped_unsafe,
            "manifest_text": "",
            "files": [],
            "summary": f"No backup files matched '{params.pattern}'",
        }

    now = time.time()
    selected = files[: params.max_files]
    records: list[dict[str, object]] = []
    manifest_lines: list[str] = []
    fresh_count = 0
    stale_count = 0
    total_bytes = 0

    for item in selected:
        stat = item.stat()
        digest = _sha256_file(item)
        age_hours = round(max(0.0, (now - stat.st_mtime) / 3600.0), 3)
        is_fresh = age_hours <= params.max_age_hours
        if is_fresh:
            fresh_count += 1
        else:
            stale_count += 1
        total_bytes += stat.st_size
        modified_at = (
            datetime.fromtimestamp(stat.st_mtime, tz=UTC).isoformat().replace("+00:00", "Z")
        )
        records.append(
            {
                "filename": item.name,
                "sha256": digest,
                "size_bytes": stat.st_size,
                "age_hours": age_hours,
                "modified_at": modified_at,
                "fresh": is_fresh,
            }
        )
        manifest_lines.append(f"{digest}  {item.name}")

    newest = records[0]
    overall_status = "fresh" if bool(newest["fresh"]) else "stale"
    summary = (
        f"Audited {len(records)} file(s) ({total_bytes}B): {fresh_count} fresh, {stale_count} stale"
    )
    return {
        "status": overall_status,
        "backup_dir": str(root),
        "pattern": params.pattern,
        "max_age_hours": params.max_age_hours,
        "total_matched": len(files),
        "audited_count": len(records),
        "fresh_count": fresh_count,
        "stale_count": stale_count,
        "total_bytes": total_bytes,
        "newest_file": newest["filename"],
        "newest_age_hours": newest["age_hours"],
        "skipped_unsafe_count": skipped_unsafe,
        "manifest_text": "\n".join(manifest_lines),
        "files": records,
        "summary": summary,
    }


def _resolve_proxmox_inventory(plugin: BasePlugin) -> ProxmoxBackupInventoryProtocol | None:
    context = plugin.context
    if context is None:
        return None
    try:
        return context.get_service("proxmox.inventory", ProxmoxBackupInventoryProtocol)
    except (LookupError, RuntimeError, TypeError):
        return None


def _serialize_proxmox_job(job: Any) -> dict[str, object]:
    return {
        "upid": getattr(job, "upid", None),
        "vmid": getattr(job, "vmid", None),
        "guest_name": getattr(job, "guest_name", None),
        "status": getattr(job, "status", None),
        "state": getattr(job, "state", None),
        "starttime": getattr(job, "starttime", None),
        "endtime": getattr(job, "endtime", None),
        "duration_seconds": getattr(job, "duration_seconds", None),
        "size_bytes": getattr(job, "size_bytes", None),
        "storage": getattr(job, "storage", None),
        "ok": bool(getattr(job, "ok", False)),
    }


class _ProxmoxNodeSummary(TypedDict):
    node: str
    stale: bool
    age_hours: object
    last_success_timestamp: object
    total_recent: int
    failed_recent: int
    recent_jobs: list[dict[str, object]]


def _serialize_proxmox_node(item: Any) -> _ProxmoxNodeSummary:
    jobs = list(getattr(item, "jobs", []) or [])
    return {
        "node": str(getattr(item, "node", "")),
        "stale": bool(getattr(item, "stale", True)),
        "age_hours": getattr(item, "age_hours", None),
        "last_success_timestamp": getattr(item, "last_success_timestamp", None),
        "total_recent": int(getattr(item, "total_recent", len(jobs))),
        "failed_recent": int(getattr(item, "failed_recent", 0)),
        "recent_jobs": [_serialize_proxmox_job(job) for job in jobs[:5]],
    }


def _proxmox_unavailable_result(
    stale_hours: int,
    reason: str,
    ctx: RunbookContext,
) -> dict[str, object]:
    ctx.log(reason, level="WARNING")
    return {
        "proxmox_available": False,
        "status": "unavailable",
        "sla_met": False,
        "stale_hours": stale_hours,
        "nodes_checked": 0,
        "stale_nodes": [],
        "total_recent_jobs": 0,
        "failed_recent_jobs": 0,
        "nodes": [],
        "message": reason,
        "summary": reason,
    }


async def _run_proxmox_sla_check(
    plugin: BasePlugin,
    params: ProxmoxSlaCheckParams,
    ctx: RunbookContext,
) -> dict[str, object]:
    provider = _resolve_proxmox_inventory(plugin)
    if provider is None:
        return _proxmox_unavailable_result(
            params.stale_hours,
            (
                "Proxmox inventory capability is not active. Enable and configure the "
                "proxmox plugin (RELIAFORGE_PROXMOX_API_URL) to audit live vzdump backups."
            ),
            ctx,
        )

    try:
        raw_nodes = await provider.list_all_backups(stale_hours=params.stale_hours)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        summary = f"Proxmox vzdump SLA query failed ({type(exc).__name__})"
        ctx.log(summary, level="ERROR")
        return {
            "proxmox_available": True,
            "status": "error",
            "sla_met": False,
            "stale_hours": params.stale_hours,
            "nodes_checked": 0,
            "stale_nodes": [],
            "total_recent_jobs": 0,
            "failed_recent_jobs": 0,
            "nodes": [],
            "error": type(exc).__name__,
            "summary": summary,
        }

    nodes = list(raw_nodes or [])
    if not nodes:
        return _proxmox_unavailable_result(
            params.stale_hours,
            (
                "Proxmox plugin is loaded but not configured or returned zero nodes. "
                "Configure RELIAFORGE_PROXMOX_API_URL to run live vzdump SLA checks."
            ),
            ctx,
        )

    selected = (
        [item for item in nodes if str(getattr(item, "node", "")) == params.node]
        if params.node is not None
        else nodes
    )
    if not selected:
        available = [str(getattr(item, "node", "")) for item in nodes]
        msg = f"Proxmox node '{params.node}' not found (available: {', '.join(available)})"
        ctx.log(msg, level="WARNING")
        return {
            "proxmox_available": True,
            "status": "not_found",
            "sla_met": False,
            "stale_hours": params.stale_hours,
            "nodes_checked": 0,
            "stale_nodes": [],
            "total_recent_jobs": 0,
            "failed_recent_jobs": 0,
            "nodes": [],
            "message": msg,
            "summary": msg,
        }

    serialized = [_serialize_proxmox_node(item) for item in selected]
    stale_nodes = [str(item["node"]) for item in serialized if item["stale"]]
    total_recent = sum(int(item["total_recent"]) for item in serialized)
    failed_recent = sum(int(item["failed_recent"]) for item in serialized)
    sla_met = not stale_nodes and failed_recent == 0

    if stale_nodes:
        status = "stale"
    elif failed_recent > 0:
        status = "degraded"
    else:
        status = "healthy"

    summary = (
        f"Proxmox vzdump SLA healthy across {len(serialized)} node(s) "
        f"({total_recent} recent jobs, threshold={params.stale_hours}h)"
        if sla_met
        else f"Proxmox vzdump SLA {status}: {len(stale_nodes)} stale node(s), "
        f"{failed_recent} failed job(s)"
    )
    ctx.log(summary, level="INFO" if sla_met else "WARNING")
    return {
        "proxmox_available": True,
        "status": status,
        "sla_met": sla_met,
        "stale_hours": params.stale_hours,
        "nodes_checked": len(serialized),
        "stale_nodes": stale_nodes,
        "total_recent_jobs": total_recent,
        "failed_recent_jobs": failed_recent,
        "nodes": serialized,
        "summary": summary,
    }


class Plugin(BasePlugin):
    """Single-file schema-driven runbook plugin for backup verification."""

    def __init__(self, manifest: PluginManifest) -> None:
        super().__init__(manifest)
        self._running = False
        self.registry = self._build_registry()
        self.router = create_runbook_router(self, self.registry)

    def _build_registry(self) -> RunbookRegistry:
        registry = RunbookRegistry(
            title="Backup Verify",
            title_zh="备份校验",
            description=(
                "Check local backup freshness, verify SHA-256 manifests, audit artifact checksums, "
                "and run live Proxmox vzdump SLA checks."
            ),
            description_zh=(
                "检查本地备份新鲜度、核验 SHA-256 校验清单、审计本地备份摘要, "
                "并支持联动 Proxmox 检查 vzdump 备份 SLA。"
            ),
        )
        self._register_freshness_action(registry)
        self._register_checksum_action(registry)
        self._register_checksum_audit_action(registry)
        self._register_proxmox_sla_action(registry)
        return registry

    def _register_freshness_action(self, registry: RunbookRegistry) -> None:
        @registry.action(
            "backup.check_freshness",
            "Check Backup Freshness",
            title_zh="检查备份新鲜度",
            description="Verify newest backup file age and size against SLA thresholds.",
            description_zh="检查最新备份文件的时间与大小是否满足 SLA 要求。",
            risk="safe",
            minimum_role="viewer",
            confirm=False,
            preview_builder=_preview_freshness,
        )
        async def check_freshness(
            params: CheckFreshnessParams,
            ctx: RunbookContext,
        ) -> dict[str, object]:
            ctx.log(f"Scanning {params.backup_dir} for pattern '{params.pattern}'")
            result = await asyncio.to_thread(_scan_freshness_sync, params)
            level: RunbookLogLevel = "INFO" if result["status"] == "fresh" else "WARNING"
            ctx.log(str(result["summary"]), level=level)
            return result

    def _register_checksum_action(self, registry: RunbookRegistry) -> None:
        @registry.action(
            "backup.verify_checksums",
            "Verify SHA-256 Checksums",
            title_zh="校验 SHA-256 摘要",
            description="Verify backup artifact SHA-256 checksums against a checksum manifest.",
            description_zh="根据校验清单文件核验本地备份文件的 SHA-256 摘要。",
            risk="safe",
            minimum_role="operator",
            confirm=False,
            preview_builder=_preview_checksums,
        )
        async def verify_checksums(
            params: VerifyChecksumsParams,
            ctx: RunbookContext,
        ) -> dict[str, object]:
            log_entries: list[tuple[RunbookLogLevel, str]] = []
            try:
                result = await asyncio.to_thread(_verify_checksums_sync, params, log_entries)
            finally:
                for level, msg in log_entries:
                    ctx.log(msg, level=level)
            ctx.log(str(result["summary"]))
            return result

    def _register_checksum_audit_action(self, registry: RunbookRegistry) -> None:
        @registry.action(
            "backup.checksum_audit",
            "Audit Backup Checksums",
            title_zh="生成备份校验审计",
            description=(
                "Compute SHA-256 checksums, file sizes, ages, and freshness summary for "
                "matching files inside backup_dir."
            ),
            description_zh=(
                "实时计算备份目录内匹配文件的 SHA-256 摘要、大小、距今时长与新鲜度汇总。"
            ),
            risk="safe",
            minimum_role="operator",
            confirm=False,
            preview_builder=_preview_checksum_audit,
        )
        async def checksum_audit(
            params: ChecksumAuditParams,
            ctx: RunbookContext,
        ) -> dict[str, object]:
            ctx.log(f"Computing SHA-256 checksum audit in {params.backup_dir} ({params.pattern})")
            result = await asyncio.to_thread(_audit_checksums_sync, params)
            skipped = result.get("skipped_unsafe_count")
            if isinstance(skipped, int) and skipped > 0:
                ctx.log(
                    f"Skipped {skipped} path(s) escaping backup_dir",
                    level="WARNING",
                )
            level: RunbookLogLevel = "INFO" if result["status"] == "fresh" else "WARNING"
            ctx.log(str(result["summary"]), level=level)
            return result

    def _register_proxmox_sla_action(self, registry: RunbookRegistry) -> None:
        @registry.action(
            "backup.proxmox_sla_check",
            "Check Proxmox Backup SLA",
            title_zh="检查 Proxmox 备份 SLA",
            description=(
                "Query live Proxmox vzdump backup tasks via proxmox.inventory and audit "
                "node freshness against the SLA threshold."
            ),
            description_zh=(
                "通过 proxmox.inventory 服务查询实时 Proxmox vzdump 备份任务并审计节点 SLA。"
            ),
            risk="safe",
            minimum_role="viewer",
            confirm=False,
            preview_builder=_preview_proxmox_sla,
        )
        async def proxmox_sla_check(
            params: ProxmoxSlaCheckParams,
            ctx: RunbookContext,
        ) -> dict[str, object]:
            ctx.log(f"Checking Proxmox vzdump backup SLA (stale_hours={params.stale_hours})")
            return await _run_proxmox_sla_check(self, params, ctx)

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
