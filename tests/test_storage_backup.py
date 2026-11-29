"""Tests for the storage_backup plugin loaded through PluginManager/PluginLoader."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from reliaforge.app import create_app
from reliaforge.auth import ManagementPrincipal
from reliaforge.config import AppSettings
from reliaforge.events import EventBus
from reliaforge.plugins.context import PluginContext
from reliaforge.plugins.contract import HealthStatus, PluginManifest
from reliaforge.plugins.settings import load_plugin_settings
from reliaforge.services import ServiceContainer

from reliaforge_plugins._shared import http as shared_http
from reliaforge_plugins._shared.audit import AuditEntryView, AuditRecordInput
from reliaforge_plugins._shared.guards import RoleName
from reliaforge_plugins._shared.http import BoundedClient
from reliaforge_plugins._shared.intents import IntentStore
from reliaforge_plugins.plugins.storage_backup.checks import (
    build_summary,
    check_directory_backup,
    check_http_backup,
    check_http_pool,
    check_local_pool,
    check_manifest_backup,
    check_mountpoint,
)
from reliaforge_plugins.plugins.storage_backup.plugin import Plugin as StorageBackupPlugin
from reliaforge_plugins.plugins.storage_backup.service import (
    StorageBackupService,
    StorageBackupServiceError,
)
from reliaforge_plugins.plugins.storage_backup.settings import (
    BackupTargetConfig,
    MountpointConfig,
    StorageBackupSettings,
    StoragePoolConfig,
)

PLUGINS_ROOT = Path(__file__).resolve().parent.parent / "src" / "reliaforge_plugins" / "plugins"


def _mock_client_factory(handler: Any) -> Any:
    def _factory(base_url: str, **kwargs: Any) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers=dict(kwargs.get("headers") or {}),
            transport=httpx.MockTransport(handler),
        )

    return _factory


def test_storage_backup_settings_validation() -> None:
    empty = StorageBackupSettings()
    assert empty.is_configured is False

    # Mountpoint validation
    with pytest.raises(ValidationError):
        MountpointConfig(id=" ", name="nas", path="/mnt/nas")
    with pytest.raises(ValidationError):
        MountpointConfig(id="nas", name="nas", path="/mnt/nas", warn_percent=0)
    with pytest.raises(ValidationError):
        MountpointConfig(
            id="nas",
            name="nas",
            path="/mnt/nas",
            warn_percent=90,
            critical_percent=90,
        )
    with pytest.raises(ValidationError):
        MountpointConfig(
            id="nas",
            name="nas",
            path="/mnt/nas",
            warn_percent=80,
            critical_percent=101,
        )
    clean_mount = MountpointConfig(id=" nas ", name=" NAS ", path=" /mnt/nas ", sentinel_file=" ")
    assert clean_mount.id == "nas"
    assert clean_mount.sentinel_file is None

    # Pool validation
    with pytest.raises(ValidationError):
        StoragePoolConfig(id="p1", name="Pool", backend="http")
    with pytest.raises(ValidationError):
        StoragePoolConfig(id="p1", name="Pool", backend="http", status_url="ftp://pool.example.com")
    with pytest.raises(ValidationError):
        StoragePoolConfig(id="p1", name="Pool", backend="zfs", path=" ")
    http_pool = StoragePoolConfig(
        id="p1",
        name="Pool",
        backend="http",
        status_url="https://storage.example.com/pool/",
    )
    assert http_pool.status_url == "https://storage.example.com/pool"

    # Backup validation
    with pytest.raises(ValidationError):
        BackupTargetConfig(id="b1", name="DB", kind="http")
    with pytest.raises(ValidationError):
        BackupTargetConfig(id="b1", name="DB", kind="http", url="ftp://backup.example.com")
    with pytest.raises(ValidationError):
        BackupTargetConfig(id="b1", name="DB", kind="directory")
    with pytest.raises(ValidationError):
        BackupTargetConfig(id="b1", name="DB", kind="directory", path="/var/dumps", max_age_hours=0)
    with pytest.raises(ValidationError):
        BackupTargetConfig(
            id="b1",
            name="DB",
            kind="directory",
            path="/var/dumps",
            min_size_bytes=-1,
        )
    with pytest.raises(ValidationError):
        BackupTargetConfig(id="b1", name="DB", kind="directory", path="/var/dumps", pattern="../*")

    # Settings JSON validation & duplicate IDs
    with pytest.raises(ValidationError):
        StorageBackupSettings(mountpoints_json="{}")
    with pytest.raises(ValidationError):
        StorageBackupSettings(pools_json="{}")
    with pytest.raises(ValidationError):
        StorageBackupSettings(backup_targets_json="{}")
    with pytest.raises(ValidationError):
        StorageBackupSettings(
            mountpoints_json=json.dumps(
                [
                    {"id": "dup", "name": "A", "path": "/a"},
                    {"id": "dup", "name": "B", "path": "/b"},
                ]
            )
        )

    configured = StorageBackupSettings(
        ca_bundle_path="  ",
        pools_json=json.dumps(
            [
                {
                    "id": "p1",
                    "name": "Main",
                    "backend": "http",
                    "status_url": "https://s.example.com/p",
                }
            ]
        ),
    )
    assert configured.ca_bundle_path is None
    assert configured.is_configured is True


def test_mountpoint_checks_silent_unmount_sentinel_and_thresholds(tmp_path: Path) -> None:
    now = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)

    # 1. Missing directory
    missing_cfg = MountpointConfig(id="m1", name="Missing", path=str(tmp_path / "missing"))
    missing_res = check_mountpoint(missing_cfg, now=now)
    assert missing_res.status == "unmounted"
    assert missing_res.mounted is False

    # 2. Path is a regular file
    not_dir = tmp_path / "file.txt"
    not_dir.write_text("x", encoding="utf-8")
    file_res = check_mountpoint(
        MountpointConfig(id="m2", name="NotDir", path=str(not_dir)),
        now=now,
    )
    assert file_res.status == "unmounted"

    # 3. Silent unmount: directory exists with content, but ismount returns False
    silent_dir = tmp_path / "silent-nfs"
    silent_dir.mkdir()
    (silent_dir / "stale.txt").write_text("old", encoding="utf-8")
    silent_res = check_mountpoint(
        MountpointConfig(id="m3", name="NFS Media", path=str(silent_dir), kind="nfs"),
        now=now,
        ismount_fn=lambda _: False,
    )
    assert silent_res.status == "unmounted"
    assert silent_res.mounted is False

    # 4. Mounted but sentinel missing
    mounted_dir = tmp_path / "mounted"
    mounted_dir.mkdir()
    (mounted_dir / "data.bin").write_text("payload", encoding="utf-8")
    sentinel_missing = check_mountpoint(
        MountpointConfig(
            id="m4",
            name="NFS Sentinel",
            path=str(mounted_dir),
            sentinel_file=".mounted",
        ),
        now=now,
        ismount_fn=lambda _: True,
        disk_usage_fn=lambda _: (1000, 400, 600),
    )
    assert sentinel_missing.mounted is True
    assert sentinel_missing.sentinel_ok is False
    assert sentinel_missing.status == "sentinel_missing"

    # 5. Traversal attempt in sentinel_file rejected safely
    outside = tmp_path / "outside.marker"
    outside.write_text("secret", encoding="utf-8")
    traversal = check_mountpoint(
        MountpointConfig(
            id="m5",
            name="Traversal",
            path=str(mounted_dir),
            sentinel_file="../outside.marker",
        ),
        now=now,
        ismount_fn=lambda _: True,
        disk_usage_fn=lambda _: (1000, 400, 600),
    )
    assert traversal.sentinel_ok is False
    assert traversal.status == "sentinel_missing"
    assert "traverses outside" in traversal.detail

    abs_outside = check_mountpoint(
        MountpointConfig(
            id="m5b",
            name="AbsTraversal",
            path=str(mounted_dir),
            sentinel_file=str(outside),
        ),
        now=now,
        ismount_fn=lambda _: True,
        disk_usage_fn=lambda _: (1000, 400, 600),
    )
    assert abs_outside.sentinel_ok is False
    assert abs_outside.status == "sentinel_missing"

    # 6. Mounted empty directory when require_non_empty=True vs False
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    empty_fail = check_mountpoint(
        MountpointConfig(id="m6", name="EmptyFail", path=str(empty_dir), require_non_empty=True),
        now=now,
        ismount_fn=lambda _: True,
        disk_usage_fn=lambda _: (1000, 100, 900),
    )
    assert empty_fail.non_empty is False
    assert empty_fail.status == "sentinel_missing"

    empty_ok = check_mountpoint(
        MountpointConfig(id="m7", name="EmptyOk", path=str(empty_dir), require_non_empty=False),
        now=now,
        ismount_fn=lambda _: True,
        disk_usage_fn=lambda _: (0, 0, 0),
    )
    assert empty_ok.status == "healthy"
    assert empty_ok.used_percent == 0.0

    # 7. Healthy with absolute sentinel inside mountpoint, plus warning & critical thresholds
    marker = mounted_dir / ".mounted"
    marker.write_text("ok", encoding="utf-8")
    healthy = check_mountpoint(
        MountpointConfig(
            id="m8",
            name="Healthy",
            path=str(mounted_dir),
            sentinel_file=str(marker),
        ),
        now=now,
        ismount_fn=lambda _: True,
        disk_usage_fn=lambda _: (1000, 500, 500),
    )
    assert healthy.status == "healthy"
    assert healthy.sentinel_ok is True

    warn = check_mountpoint(
        MountpointConfig(id="m9", name="Warn", path=str(mounted_dir), sentinel_file=".mounted"),
        now=now,
        ismount_fn=lambda _: True,
        disk_usage_fn=lambda _: (1000, 850, 150),
    )
    assert warn.status == "warning"

    crit = check_mountpoint(
        MountpointConfig(id="m10", name="Crit", path=str(mounted_dir), sentinel_file=".mounted"),
        now=now,
        ismount_fn=lambda _: True,
        disk_usage_fn=lambda _: (1000, 950, 50),
    )
    assert crit.status == "critical"

    # 8. OSError handling
    def _boom(_: str) -> bool:
        raise OSError("stale NFS file handle")

    errored = check_mountpoint(
        MountpointConfig(id="m11", name="Stale", path=str(mounted_dir)),
        now=now,
        ismount_fn=_boom,
    )
    assert errored.status == "error"


async def test_storage_pool_checks_local_sidecar_inspector_and_http(tmp_path: Path) -> None:
    now = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)

    # Missing local pool
    missing = check_local_pool(
        StoragePoolConfig(id="p0", name="Missing", backend="local", path=str(tmp_path / "no")),
        now=now,
    )
    assert missing.status == "error"
    assert missing.state == "offline"

    # Healthy plain local pool
    plain_dir = tmp_path / "plain"
    plain_dir.mkdir()
    plain_res = check_local_pool(
        StoragePoolConfig(id="p1", name="Local", backend="local", path=str(plain_dir)),
        now=now,
        disk_usage_fn=lambda _: (1000, 500, 500),
    )
    assert plain_res.status == "healthy"
    assert plain_res.state == "online"

    # Sidecar degraded pool with scrub errors & error_count
    zfs_dir = tmp_path / "tank"
    zfs_dir.mkdir()
    (zfs_dir / ".pool-status.json").write_text(
        json.dumps(
            {
                "state": "degraded",
                "scrub_status": "errors",
                "last_scrub_at": "2026-11-28T04:00:00Z",
                "error_count": 3,
            }
        ),
        encoding="utf-8",
    )
    zfs_res = check_local_pool(
        StoragePoolConfig(id="p2", name="Tank", backend="zfs", path=str(zfs_dir)),
        now=now,
        disk_usage_fn=lambda _: (1000, 600, 400),
    )
    assert zfs_res.status == "degraded"
    assert zfs_res.state == "degraded"
    assert zfs_res.scrub_status == "errors"
    assert zfs_res.error_count == 3

    # Corrupt sidecar returns error
    bad_dir = tmp_path / "bad-sidecar"
    bad_dir.mkdir()
    (bad_dir / "pool-status.json").write_text("[]", encoding="utf-8")
    bad_res = check_local_pool(
        StoragePoolConfig(id="p3", name="Bad", backend="btrfs", path=str(bad_dir)),
        now=now,
        disk_usage_fn=lambda _: (1000, 100, 900),
    )
    assert bad_res.status == "error"

    # Injectable inspector warning threshold
    warn_res = check_local_pool(
        StoragePoolConfig(id="p4", name="Mdadm", backend="mdadm", path=str(plain_dir)),
        now=now,
        disk_usage_fn=lambda _: (1000, 820, 180),
        pool_inspector=lambda _: {
            "state": "online",
            "scrub_status": "clean",
            "last_scrub_at": now.timestamp(),
            "error_count": 0,
        },
    )
    assert warn_res.status == "warning"
    assert warn_res.scrub_status == "healthy"

    # HTTP pools (healthy, critical usage, HTTP error)
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/pool/ok":
            return httpx.Response(
                200,
                json={
                    "state": "online",
                    "scrub_status": "in_progress",
                    "last_scrub_at": "invalid-date",
                    "error_count": 0,
                    "total_bytes": 2000,
                    "used_bytes": 800,
                },
            )
        if request.url.path == "/pool/full":
            return httpx.Response(
                200,
                json={
                    "state": "online",
                    "scrub_status": "healthy",
                    "used_percent": 95.5,
                    "total_bytes": 1000,
                    "used_bytes": 955,
                    "free_bytes": 45,
                },
            )
        if request.url.path == "/pool/bad-json":
            return httpx.Response(200, text="not-json")
        return httpx.Response(502, json={"error": "bad gateway"})

    async with BoundedClient(
        httpx.AsyncClient(
            base_url="https://storage.example.com",
            transport=httpx.MockTransport(handler),
        )
    ) as client:
        ok_http = await check_http_pool(
            StoragePoolConfig(
                id="hp1",
                name="Remote OK",
                backend="http",
                status_url="https://storage.example.com/pool/ok?detail=1",
            ),
            client=client,
            now=now,
        )
        assert ok_http.status == "healthy"
        assert ok_http.free_bytes == 1200
        assert ok_http.last_scrub_at is None

        full_http = await check_http_pool(
            StoragePoolConfig(
                id="hp2",
                name="Remote Full",
                backend="http",
                status_url="https://storage.example.com/pool/full",
            ),
            client=client,
            now=now,
        )
        assert full_http.status == "degraded"

        bad_json_http = await check_http_pool(
            StoragePoolConfig(
                id="hp3",
                name="Remote BadJson",
                backend="http",
                status_url="https://storage.example.com/pool/bad-json",
            ),
            client=client,
            now=now,
        )
        assert bad_json_http.status == "error"

        err_http = await check_http_pool(
            StoragePoolConfig(
                id="hp4",
                name="Remote Err",
                backend="http",
                status_url="https://storage.example.com/pool/down",
            ),
            client=client,
            now=now,
        )
        assert err_http.status == "error"


async def test_backup_checks_directory_manifest_http_and_summary(tmp_path: Path) -> None:
    now = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)

    # 1. Directory backup: missing dir, empty match (ignoring subdirs), small file, stale, fresh
    missing_dir = check_directory_backup(
        BackupTargetConfig(id="b1", name="Missing", kind="directory", path=str(tmp_path / "none")),
        now=now,
    )
    assert missing_dir.status == "missing"

    bdir = tmp_path / "dumps"
    bdir.mkdir()
    (bdir / "subdir.tar").mkdir()
    no_match = check_directory_backup(
        BackupTargetConfig(
            id="b2",
            name="Empty",
            kind="directory",
            path=str(bdir),
            pattern="*.tar",
        ),
        now=now,
    )
    assert no_match.status == "missing"

    old_file = bdir / "pg-01.tar"
    old_file.write_bytes(b"x" * 2048)
    stale_ts = (now - timedelta(hours=30)).timestamp()
    os.utime(old_file, (stale_ts, stale_ts))
    stale_res = check_directory_backup(
        BackupTargetConfig(
            id="b3",
            name="PG Dump",
            kind="directory",
            path=str(bdir),
            pattern="*.tar",
            max_age_hours=24.0,
            min_size_bytes=1024,
        ),
        now=now,
    )
    assert stale_res.status == "stale"
    assert stale_res.age_hours == 30.0

    tiny_newest = bdir / "pg-02.tar"
    tiny_newest.write_bytes(b"tiny")
    fresh_ts = (now - timedelta(hours=1)).timestamp()
    os.utime(tiny_newest, (fresh_ts, fresh_ts))
    small_res = check_directory_backup(
        BackupTargetConfig(
            id="b4",
            name="PG Small",
            kind="directory",
            path=str(bdir),
            pattern="*.tar",
            max_age_hours=24.0,
            min_size_bytes=1024,
        ),
        now=now,
    )
    assert small_res.status == "failed"

    good_newest = bdir / "pg-03.tar"
    good_newest.write_bytes(b"z" * 4096)
    newest_ts = (now - timedelta(minutes=30)).timestamp()
    os.utime(good_newest, (newest_ts, newest_ts))
    fresh_res = check_directory_backup(
        BackupTargetConfig(
            id="b5",
            name="PG Fresh",
            kind="directory",
            path=str(bdir),
            pattern="*.tar",
            max_age_hours=24.0,
            min_size_bytes=1024,
        ),
        now=now,
    )
    assert fresh_res.status == "fresh"
    assert fresh_res.last_snapshot_id == "pg-03.tar"

    # 2. Manifest backup: missing, malformed, failed status, missing timestamp, severe stale, fresh
    missing_manifest = check_manifest_backup(
        BackupTargetConfig(id="m1", name="NoMan", kind="manifest", path=str(tmp_path / "m.json")),
        now=now,
    )
    assert missing_manifest.status == "missing"

    bad_man = tmp_path / "bad-manifest.json"
    bad_man.write_text("{bad", encoding="utf-8")
    assert (
        check_manifest_backup(
            BackupTargetConfig(id="m2", name="BadMan", kind="manifest", path=str(bad_man)),
            now=now,
        ).status
        == "failed"
    )

    failed_man = tmp_path / "failed-manifest.json"
    failed_man.write_text(json.dumps({"status": "failed", "snapshot_id": "s-1"}), encoding="utf-8")
    assert (
        check_manifest_backup(
            BackupTargetConfig(id="m3", name="FailMan", kind="manifest", path=str(failed_man)),
            now=now,
        ).status
        == "failed"
    )

    no_ts_man = tmp_path / "nots-manifest.json"
    no_ts_man.write_text(json.dumps({"status": "ok"}), encoding="utf-8")
    assert (
        check_manifest_backup(
            BackupTargetConfig(id="m4", name="NoTs", kind="manifest", path=str(no_ts_man)),
            now=now,
        ).status
        == "missing"
    )

    very_stale_man = tmp_path / "stale-manifest.json"
    very_stale_man.write_text(
        json.dumps(
            {
                "status": "ok",
                "snapshot_id": "snap-20261126-01",
                "last_success_at": (now - timedelta(hours=60)).isoformat(),
                "size_bytes": 5000,
            }
        ),
        encoding="utf-8",
    )
    very_stale_res = check_manifest_backup(
        BackupTargetConfig(
            id="m5",
            name="VeryStale",
            kind="manifest",
            path=str(very_stale_man),
            max_age_hours=24.0,
        ),
        now=now,
    )
    assert very_stale_res.status == "stale"

    # 3. HTTP backup target
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/backups/ok":
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "snapshot_id": "restic-0099",
                    "last_success_at": (now - timedelta(hours=2)).isoformat(),
                    "size_bytes": 8192,
                },
            )
        return httpx.Response(500, json={"error": "timeout"})

    async with BoundedClient(
        httpx.AsyncClient(
            base_url="https://backup.example.com",
            transport=httpx.MockTransport(handler),
        )
    ) as client:
        http_ok = await check_http_backup(
            BackupTargetConfig(
                id="hb1",
                name="Restic Offsite",
                kind="http",
                url="https://backup.example.com/backups/ok",
                max_age_hours=12.0,
                min_size_bytes=1024,
            ),
            client=client,
            now=now,
        )
        assert http_ok.status == "fresh"

        http_err = await check_http_backup(
            BackupTargetConfig(
                id="hb2",
                name="Restic Err",
                kind="http",
                url="https://backup.example.com/backups/down",
            ),
            client=client,
            now=now,
        )
        assert http_err.status == "failed"

    # 4. Summary severity & counters (mild stale -> warning, >2x stale -> danger)
    summary = build_summary(
        configured=True,
        mounts=[],
        pools=[],
        backups=[fresh_res, stale_res, very_stale_res, small_res],
    )
    assert summary.backups_total == 4
    assert summary.backups_fresh == 1
    assert summary.backups_stale == 2
    assert summary.backups_failed == 1
    assert [issue.severity for issue in summary.issues] == ["danger", "danger", "warning"]


def test_storage_backup_unconfigured_boots_degraded_without_leaking_details(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("RELIAFORGE_STORAGE_BACKUP_MOUNTPOINTS_JSON", raising=False)
    monkeypatch.delenv("RELIAFORGE_STORAGE_BACKUP_POOLS_JSON", raising=False)
    monkeypatch.delenv("RELIAFORGE_STORAGE_BACKUP_BACKUP_TARGETS_JSON", raising=False)

    settings = AppSettings(
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=str(PLUGINS_ROOT),
        plugin_entry_points=False,
        enabled_plugins=["storage_backup"],
    )
    with TestClient(create_app(settings)) as client:
        view = client.get("/api/v1/plugins/storage_backup").json()
        assert view["state"] == "running"
        assert view["health"] == {"status": "degraded", "details": {"configured": False}}

        summary = client.get("/api/v1/plugins/storage_backup/summary")
        assert summary.status_code == 200
        assert summary.json()["configured"] is False

        snap = client.get("/api/v1/plugins/storage_backup/snapshot")
        assert snap.status_code == 200
        assert snap.json()["configured"] is False
        assert snap.json()["last_checked_at"] is None


async def test_storage_backup_full_flow_rbac_fail_closed_audit_and_capability(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    mount_dir = tmp_path / "nfs-data"
    mount_dir.mkdir()
    (mount_dir / ".mounted").write_text("ok", encoding="utf-8")

    pool_dir = tmp_path / "local-pool"
    pool_dir.mkdir()

    dump_dir = tmp_path / "pg-dumps"
    dump_dir.mkdir()
    (dump_dir / "pg-20261128.sql").write_bytes(b"x" * 2048)

    manifest_file = tmp_path / "vault-manifest.json"
    manifest_file.write_text(
        json.dumps(
            {
                "status": "ok",
                "snapshot_id": "vault-snap-001",
                "last_success_at": (datetime.now(UTC) - timedelta(hours=30)).isoformat(),
                "size_bytes": 4096,
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setenv(
        "RELIAFORGE_STORAGE_BACKUP_MOUNTPOINTS_JSON",
        json.dumps(
            [
                {
                    "id": "nfs-media",
                    "name": "Media Share",
                    "path": str(mount_dir),
                    "kind": "nfs",
                    "sentinel_file": ".mounted",
                }
            ]
        ),
    )
    monkeypatch.setenv(
        "RELIAFORGE_STORAGE_BACKUP_POOLS_JSON",
        json.dumps(
            [
                {"id": "local-ssd", "name": "Local SSD", "backend": "local", "path": str(pool_dir)},
                {
                    "id": "nas-zfs",
                    "name": "NAS ZFS",
                    "backend": "http",
                    "status_url": "https://storage.example.com/api/pools/nas",
                },
            ]
        ),
    )
    monkeypatch.setenv(
        "RELIAFORGE_STORAGE_BACKUP_BACKUP_TARGETS_JSON",
        json.dumps(
            [
                {
                    "id": "pg-daily",
                    "name": "Postgres Daily",
                    "kind": "directory",
                    "path": str(dump_dir),
                    "pattern": "*.sql",
                    "min_size_bytes": 1024,
                },
                {
                    "id": "vault-man",
                    "name": "Vault Snapshot",
                    "kind": "manifest",
                    "path": str(manifest_file),
                    "max_age_hours": 24.0,
                },
                {
                    "id": "offsite-http",
                    "name": "Offsite Restic",
                    "kind": "http",
                    "url": "https://backup.example.com/api/backups/offsite",
                },
            ]
        ),
    )
    monkeypatch.setenv("RELIAFORGE_STORAGE_BACKUP_API_TOKEN", "example-token-placeholder")

    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("authorization") == "Bearer example-token-placeholder"
        if request.url.path == "/api/pools/nas":
            return httpx.Response(
                200,
                json={
                    "state": "degraded",
                    "scrub_status": "healthy",
                    "error_count": 1,
                    "total_bytes": 10000,
                    "used_bytes": 6000,
                    "free_bytes": 4000,
                },
            )
        if request.url.path == "/api/backups/offsite":
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "snapshot_id": "restic-20261128",
                    "last_success_at": datetime.now(UTC).isoformat(),
                    "size_bytes": 16384,
                },
            )
        return httpx.Response(404)

    factory = _mock_client_factory(handler)

    # 1. Fail closed when ops_audit is not enabled
    no_audit_settings = AppSettings(
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=str(PLUGINS_ROOT),
        plugin_entry_points=False,
        enabled_plugins=["storage_backup"],
    )
    with patch.object(shared_http, "build_async_client", side_effect=factory):
        with TestClient(create_app(no_audit_settings)) as client:
            res = client.post(
                "/api/v1/plugins/storage_backup/actions/preview",
                json={"action": "check_now"},
            )
            assert res.status_code == 503
            assert res.json()["detail"] == "audit_unavailable"

    # 2. Full flow with ops_audit + RBAC + summary + snapshot + health privacy check
    dev_settings = AppSettings(
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=str(PLUGINS_ROOT),
        plugin_entry_points=False,
        enabled_plugins=["ops_audit", "storage_backup"],
    )
    with (
        patch.object(shared_http, "build_async_client", side_effect=factory),
        patch("os.path.ismount", return_value=True),
    ):
        app = create_app(dev_settings)
        with TestClient(app) as client:
            snap_res = client.get("/api/v1/plugins/storage_backup/snapshot")
            assert snap_res.status_code == 200
            snap = snap_res.json()
            assert snap["configured"] is True
            assert snap["summary"]["mounts_total"] == 1
            assert snap["summary"]["mounts_healthy"] == 1
            assert snap["summary"]["mounts_unhealthy"] == 0
            assert snap["summary"]["pools_total"] == 2
            assert snap["summary"]["pools_degraded"] == 1
            assert snap["summary"]["backups_total"] == 3
            assert snap["summary"]["backups_fresh"] == 2
            assert snap["summary"]["backups_stale"] == 1

            summary_res = client.get("/api/v1/plugins/storage_backup/summary")
            assert summary_res.status_code == 200
            assert summary_res.json() == snap["summary"]

            plugin = app.state.plugin_manager._records["storage_backup"].instance
            assert plugin is not None and plugin.service is not None
            cap_summary = await plugin.service.get_summary()
            assert cap_summary.model_dump(mode="json") == snap["summary"]

            # Ensure health_snapshot never leaks paths, URLs, or secrets
            health = plugin.health()
            assert health.status is HealthStatus.DEGRADED
            serialized = json.dumps(health.model_dump(mode="json"))
            assert str(mount_dir) not in serialized
            assert "storage.example.com" not in serialized
            assert "backup.example.com" not in serialized
            assert "example-token-placeholder" not in serialized

            # Preview & execute check_now
            preview = client.post(
                "/api/v1/plugins/storage_backup/actions/preview",
                json={"action": "check_now"},
            )
            assert preview.status_code == 200
            preview_body = preview.json()
            assert preview_body["risk"] == "safe"
            assert preview_body["action_id"] == "check_now"
            token = preview_body["token"]

            executed = client.post(
                "/api/v1/plugins/storage_backup/actions/execute",
                json={"token": token},
            )
            assert executed.status_code == 200
            exec_body = executed.json()
            assert exec_body["status"] == "succeeded"
            assert exec_body["audit_id"].startswith("aud-")

            # Replay rejected
            replay = client.post(
                "/api/v1/plugins/storage_backup/actions/execute",
                json={"token": token},
            )
            assert replay.status_code == 404

            # Audit log contains storage.check_now without secrets
            audit_res = client.get("/api/v1/plugins/ops_audit/entries")
            assert audit_res.status_code == 200
            entries = audit_res.json()["entries"]
            assert any(e["action_id"] == "storage.check_now" for e in entries)

            # Stopping ops_audit causes execute to fail closed
            preview2 = client.post(
                "/api/v1/plugins/storage_backup/actions/preview",
                json={"action": "check_now"},
            )
            token2 = preview2.json()["token"]
            assert client.post("/api/v1/plugins/ops_audit/stop").status_code == 200
            fail_closed = client.post(
                "/api/v1/plugins/storage_backup/actions/execute",
                json={"token": token2},
            )
            assert fail_closed.status_code == 503
            assert fail_closed.json()["detail"] == "audit_unavailable"

            # Viewer role rejected with 403
            from reliaforge.auth import current_principal

            class _ViewerPrincipal(ManagementPrincipal):
                role: RoleName = "viewer"

            app.dependency_overrides[current_principal] = lambda: _ViewerPrincipal(
                identity="viewer@example.com",
                source="proxy",
            )
            try:
                denied_preview = client.post(
                    "/api/v1/plugins/storage_backup/actions/preview",
                    json={"action": "check_now"},
                )
                assert denied_preview.status_code == 403
                denied_exec = client.post(
                    "/api/v1/plugins/storage_backup/actions/execute",
                    json={"token": "x" * 20},
                )
                assert denied_exec.status_code == 403
            finally:
                app.dependency_overrides.pop(current_principal, None)


async def test_storage_backup_intent_errors_and_service_lifecycle(tmp_path: Path) -> None:
    class _FakeRecorder:
        def __init__(self) -> None:
            self.entries: list[AuditEntryView] = []

        async def record(self, entry: AuditRecordInput) -> AuditEntryView:
            view = AuditEntryView(
                id=f"aud-{len(self.entries) + 1}",
                timestamp=datetime.now(UTC),
                plugin_id=entry.plugin_id,
                actor=entry.actor,
                action=entry.action,
                target=entry.target,
                risk=entry.risk,
                outcome=entry.outcome,
                reason=entry.reason,
                metadata=entry.metadata,
            )
            self.entries.append(view)
            return view

        async def query(self, **_: Any) -> list[AuditEntryView]:
            return self.entries

    manifest = PluginManifest.model_validate(
        json.loads((PLUGINS_ROOT / "storage_backup" / "manifest.json").read_text(encoding="utf-8"))
    )
    plugin = StorageBackupPlugin(manifest)
    plugin.mark_validated()
    services = ServiceContainer()
    services.register("ops_audit.recorder", "ops_audit", _FakeRecorder())
    ctx = PluginContext(
        "storage_backup",
        services,
        EventBus(1.0),
        manifest.capabilities,
        load_plugin_settings(StorageBackupSettings, "storage_backup"),
        dependencies=("ops_audit",),
    )
    assert await plugin.initialize(ctx) is True
    assert await plugin.start() is True
    assert plugin.service is not None

    # Healthy initial snapshot before first poll (on configured service)
    fake_now = [100.0]
    cfg_service = StorageBackupService(
        StorageBackupSettings(
            mountpoints_json=json.dumps([{"id": "m1", "name": "M1", "path": str(tmp_path)}])
        ),
        ismount_fn=lambda _: True,
        disk_usage_fn=lambda _: (1000, 100, 900),
    )
    cfg_service._intents = IntentStore(ttl_seconds=5.0, clock=lambda: fake_now[0])
    assert cfg_service.is_configured is True
    assert cfg_service.health_snapshot().status is HealthStatus.HEALTHY

    plugin.service = cfg_service
    preview = await cfg_service.preview_check_now(actor="alice@example.com", plugin=plugin)
    with pytest.raises(StorageBackupServiceError) as mismatch:
        await cfg_service.execute_check_now(
            token=preview.token,
            actor="bob@example.com",
            plugin=plugin,
        )
    assert mismatch.value.status_code == 403

    preview_exp = await cfg_service.preview_check_now(actor="alice@example.com", plugin=plugin)
    fake_now[0] = 200.0
    with pytest.raises(StorageBackupServiceError) as expired:
        await cfg_service.execute_check_now(
            token=preview_exp.token,
            actor="alice@example.com",
            plugin=plugin,
        )
    assert expired.value.status_code == 410

    cfg_service.set_client(BoundedClient(httpx.AsyncClient(base_url="https://example.com")))
    await cfg_service.stop()
    await plugin.stop()
    assert plugin.health().status is HealthStatus.STOPPED


def _make_fake_proxmox_inventory(*, refresh_counter: list[int] | None = None) -> Any:
    now_ts = int(datetime.now(UTC).timestamp())

    class _FakeProxmoxInventory:
        async def list_all_storage(self) -> list[Any]:
            if refresh_counter is not None:
                refresh_counter[0] += 1
            return [
                SimpleNamespace(
                    node="pve-1",
                    storages=[
                        SimpleNamespace(
                            storage="local-lvm",
                            type="lvmthin",
                            active=True,
                            used_bytes=700,
                            total_bytes=1000,
                            avail_bytes=300,
                            used_fraction=0.70,
                        ),
                        SimpleNamespace(
                            storage="fast-nvme",
                            type="dir",
                            active=True,
                            used_bytes=850,
                            total_bytes=1000,
                            avail_bytes=150,
                            used_fraction=0.85,
                        ),
                        SimpleNamespace(
                            storage="archive-nfs",
                            type="nfs",
                            active=False,
                            used_bytes=100,
                            total_bytes=1000,
                            avail_bytes=900,
                            used_fraction=0.10,
                        ),
                        SimpleNamespace(
                            storage="rpool",
                            type="zfspool",
                            active=True,
                            used_bytes=400,
                            total_bytes=1000,
                            avail_bytes=600,
                            used_fraction=0.40,
                        ),
                    ],
                ),
            ]

        async def list_all_disks(self) -> list[Any]:
            return [
                SimpleNamespace(
                    node="pve-1",
                    has_warnings=True,
                    disks=[
                        SimpleNamespace(
                            devpath="/dev/nvme0n1",
                            model="NVMe Healthy",
                            serial="S1",
                            size_bytes=1_000_000_000,
                            disk_type="nvme",
                            health="PASSED",
                            wearout=85,
                            temperature_c=38,
                            used="LVM",
                        ),
                        SimpleNamespace(
                            devpath="/dev/nvme1n1",
                            model="NVMe Aging",
                            serial="S2",
                            size_bytes=1_000_000_000,
                            disk_type="nvme",
                            health="PASSED",
                            wearout=31,
                            temperature_c=42,
                            used="ZFS",
                        ),
                        SimpleNamespace(
                            devpath="/dev/sda",
                            model="SATA Critical",
                            serial="S3",
                            size_bytes=2_000_000_000,
                            disk_type="ssd",
                            health="PASSED",
                            wearout=12,
                            temperature_c=45,
                            used="ZFS",
                        ),
                        SimpleNamespace(
                            devpath="/dev/sdb",
                            model="HDD Hot",
                            serial="S4",
                            size_bytes=4_000_000_000,
                            disk_type="hdd",
                            health="FAILED",
                            wearout=None,
                            temperature_c=68,
                            used="",
                        ),
                    ],
                    zfs_pools=[
                        SimpleNamespace(
                            name="rpool",
                            health="ONLINE",
                            size_bytes=1000,
                            alloc_bytes=400,
                            free_bytes=600,
                            frag_percent=5.0,
                            degraded=False,
                        ),
                        SimpleNamespace(
                            name="tank-extra",
                            health="DEGRADED",
                            size_bytes=4000,
                            alloc_bytes=2000,
                            free_bytes=2000,
                            frag_percent=12.0,
                            degraded=True,
                        ),
                    ],
                ),
            ]

        async def list_all_backups(self, *, stale_hours: int = 48) -> list[Any]:
            return [
                SimpleNamespace(
                    node="pve-1",
                    stale_threshold_hours=stale_hours,
                    last_success_timestamp=now_ts - 3600,
                    age_hours=1.0,
                    stale=False,
                    total_recent=13,
                    failed_recent=0,
                    jobs=[
                        SimpleNamespace(
                            upid="UPID:pve-1:001",
                            vmid="102",
                            guest_name="homelab-k3s-01",
                            status="OK",
                            state="stopped",
                            starttime=now_ts - 3900,
                            endtime=now_ts - 3600,
                            duration_seconds=300,
                            size_bytes=5_368_709_120,
                            storage="vol2-media",
                            ok=True,
                        ),
                    ],
                ),
                SimpleNamespace(
                    node="pve-2",
                    stale_threshold_hours=stale_hours,
                    last_success_timestamp=now_ts - 72 * 3600,
                    age_hours=72.0,
                    stale=True,
                    total_recent=2,
                    failed_recent=1,
                    jobs=[],
                ),
                SimpleNamespace(
                    node="pve-3",
                    stale_threshold_hours=stale_hours,
                    last_success_timestamp=None,
                    age_hours=None,
                    stale=True,
                    total_recent=1,
                    failed_recent=1,
                    jobs=[],
                ),
            ]

    return _FakeProxmoxInventory()


async def test_storage_backup_proxmox_federation_smart_vzdump_and_refresh_route(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("RELIAFORGE_STORAGE_BACKUP_MOUNTPOINTS_JSON", raising=False)
    monkeypatch.delenv("RELIAFORGE_STORAGE_BACKUP_POOLS_JSON", raising=False)
    monkeypatch.delenv("RELIAFORGE_STORAGE_BACKUP_BACKUP_TARGETS_JSON", raising=False)

    refresh_counter = [0]
    manifest = PluginManifest.model_validate(
        json.loads((PLUGINS_ROOT / "storage_backup" / "manifest.json").read_text(encoding="utf-8"))
    )
    assert any(dep.id == "proxmox" and dep.optional for dep in manifest.dependencies)

    settings = AppSettings(
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=str(PLUGINS_ROOT),
        plugin_entry_points=False,
        enabled_plugins=["storage_backup"],
    )
    app = create_app(settings)
    with TestClient(app) as client:
        plugin = app.state.plugin_manager._records["storage_backup"].instance
        assert plugin is not None and plugin.service is not None
        plugin.service._proxmox_inventory_getter = lambda: _make_fake_proxmox_inventory(
            refresh_counter=refresh_counter
        )

        snap_res = client.get("/api/v1/plugins/storage_backup/snapshot")
        assert snap_res.status_code == 200
        snap = snap_res.json()
        assert snap["configured"] is True
        assert snap["last_checked_at"] is not None
        assert refresh_counter[0] == 1

        # Cached snapshot does not re-query unless refresh=true
        cached_res = client.get("/api/v1/plugins/storage_backup/snapshot")
        assert cached_res.status_code == 200
        assert refresh_counter[0] == 1

        # Direct 1-click refresh=true re-queries live telemetry
        fresh_res = client.get("/api/v1/plugins/storage_backup/snapshot?refresh=true")
        assert fresh_res.status_code == 200
        assert refresh_counter[0] == 2

        pools_by_id = {p["id"]: p for p in snap["pools"]}
        assert pools_by_id["pve:pve-1:local-lvm"]["status"] == "healthy"
        assert pools_by_id["pve:pve-1:local-lvm"]["source"] == "proxmox"
        assert pools_by_id["pve:pve-1:local-lvm"]["backend"] == "proxmox"
        assert pools_by_id["pve:pve-1:fast-nvme"]["status"] == "warning"
        assert pools_by_id["pve:pve-1:archive-nfs"]["status"] == "degraded"
        assert pools_by_id["pve:pve-1:rpool"]["backend"] == "zfs"
        assert pools_by_id["pve:pve-1:tank-extra"]["status"] == "degraded"

        disks_by_dev = {d["devpath"]: d for d in snap["disks"]}
        assert disks_by_dev["/dev/nvme0n1"]["status"] == "healthy"
        assert disks_by_dev["/dev/nvme1n1"]["status"] == "warning"
        assert disks_by_dev["/dev/sda"]["status"] == "danger"
        assert disks_by_dev["/dev/sdb"]["status"] == "danger"

        issues = snap["summary"]["issues"]
        assert any(
            item["kind"] == "pool" and item["severity"] == "warning" and "31%" in item["detail"]
            for item in issues
        )
        assert any(
            item["kind"] == "pool" and item["severity"] == "danger" and "12%" in item["detail"]
            for item in issues
        )

        backups_by_id = {b["id"]: b for b in snap["backups"]}
        assert backups_by_id["pve-backup:pve-1"]["kind"] == "proxmox_vzdump"
        assert backups_by_id["pve-backup:pve-1"]["source"] == "proxmox"
        assert backups_by_id["pve-backup:pve-1"]["status"] == "fresh"
        assert backups_by_id["pve-backup:pve-1"]["size_bytes"] == 5_368_709_120
        assert "homelab-k3s-01" in backups_by_id["pve-backup:pve-1"]["detail"]
        assert backups_by_id["pve-backup:pve-2"]["status"] == "stale"
        assert backups_by_id["pve-backup:pve-3"]["status"] == "failed"

        assert plugin.health().status is HealthStatus.DEGRADED


async def test_storage_backup_proxmox_resilience_older_partial_and_failing_providers(
    tmp_path: Path,
) -> None:
    manifest = PluginManifest.model_validate(
        json.loads((PLUGINS_ROOT / "storage_backup" / "manifest.json").read_text(encoding="utf-8"))
    )

    # 1. Context with proxmox dependency and an older provider missing list_all_* methods
    class _LegacyProxmoxProvider:
        async def get_overview(self) -> dict[str, Any]:
            return {"configured": True}

    plugin = StorageBackupPlugin(manifest)
    plugin.mark_validated()
    services = ServiceContainer()
    services.register("proxmox.inventory", "proxmox", _LegacyProxmoxProvider())
    ctx = PluginContext(
        "storage_backup",
        services,
        EventBus(1.0),
        manifest.capabilities,
        StorageBackupSettings(),
        dependencies=("ops_audit", "proxmox"),
    )
    assert await plugin.initialize(ctx) is True
    assert plugin.service is not None
    legacy_snap = await plugin.service.get_snapshot()
    assert legacy_snap.configured is False
    assert legacy_snap.last_checked_at is None

    # 2. Partial provider (only list_all_storage) + unconfigured proxmox returning []
    class _EmptyProxmoxProvider:
        async def list_all_storage(self) -> list[Any]:
            return []

        async def list_all_disks(self) -> list[Any]:
            return []

        async def list_all_backups(self, *, stale_hours: int = 48) -> list[Any]:
            return []

    services_empty = ServiceContainer()
    services_empty.register("proxmox.inventory", "proxmox", _EmptyProxmoxProvider())
    ctx_empty = PluginContext(
        "storage_backup",
        services_empty,
        EventBus(1.0),
        manifest.capabilities,
        StorageBackupSettings(),
        dependencies=("proxmox",),
    )
    plugin_empty = StorageBackupPlugin(manifest)
    plugin_empty.mark_validated()
    await plugin_empty.initialize(ctx_empty)
    assert plugin_empty.service is not None
    empty_snap = await plugin_empty.service.get_snapshot()
    assert empty_snap.configured is False

    # 3. Failing Proxmox provider does not crash local mountpoint or valid list_all_storage
    class _FlakyProxmoxProvider:
        async def list_all_storage(self) -> list[Any]:
            return [
                SimpleNamespace(
                    node="pve-1",
                    storages=[
                        SimpleNamespace(
                            storage="local",
                            type="dir",
                            active=True,
                            used_bytes=200,
                            total_bytes=1000,
                            avail_bytes=800,
                            used_fraction=0.20,
                        )
                    ],
                )
            ]

        async def list_all_disks(self) -> list[Any]:
            raise RuntimeError("proxmox disks timeout")

        async def list_all_backups(self, *, stale_hours: int = 48) -> list[Any]:
            raise RuntimeError("proxmox backups error")

    mount_dir = tmp_path / "mnt"
    mount_dir.mkdir()
    (mount_dir / "file.txt").write_text("ok", encoding="utf-8")
    flaky_service = StorageBackupService(
        StorageBackupSettings(
            mountpoints_json=json.dumps([{"id": "m1", "name": "Local Mnt", "path": str(mount_dir)}])
        ),
        ismount_fn=lambda _: True,
        disk_usage_fn=lambda _: (1000, 300, 700),
        proxmox_inventory_getter=lambda: _FlakyProxmoxProvider(),
    )
    res = await flaky_service.check_all_once()
    assert res.configured is True
    assert len(res.mounts) == 1
    assert res.mounts[0].status == "healthy"
    assert len(res.pools) == 1
    assert res.pools[0].id == "pve:pve-1:local"
    assert res.disks == []
    assert res.backups == []
    assert flaky_service.health_snapshot().status is HealthStatus.HEALTHY


async def test_storage_backup_plugin_context_full_proxmox_lifecycle() -> None:
    manifest = PluginManifest.model_validate(
        json.loads((PLUGINS_ROOT / "storage_backup" / "manifest.json").read_text(encoding="utf-8"))
    )
    plugin = StorageBackupPlugin(manifest)
    plugin.mark_validated()
    services = ServiceContainer()
    services.register("proxmox.inventory", "proxmox", _make_fake_proxmox_inventory())
    ctx = PluginContext(
        "storage_backup",
        services,
        EventBus(1.0),
        manifest.capabilities,
        StorageBackupSettings(),
        dependencies=("ops_audit", "proxmox"),
    )
    assert await plugin.initialize(ctx) is True
    assert await plugin.start() is True
    assert plugin.service is not None
    snap = await plugin.service.get_snapshot(refresh=True)
    assert snap.configured is True
    assert len(snap.pools) == 5
    assert len(snap.disks) == 4
    assert len(snap.backups) == 3
    assert plugin.health().status is HealthStatus.DEGRADED
    await plugin.stop()
    assert plugin.health().status is HealthStatus.STOPPED
