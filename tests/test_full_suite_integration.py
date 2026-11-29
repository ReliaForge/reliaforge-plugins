"""End-to-end integration test loading all 9 official plugins together in ReliaForge."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from reliaforge.app import create_app
from reliaforge.config import AppSettings

ALL_OFFICIAL_PLUGINS = {
    "docker_compose",
    "edge_health",
    "gitops_argocd",
    "infra_overview",
    "kubernetes",
    "observability",
    "ops_audit",
    "proxmox",
    "storage_backup",
}

EXPECTED_OVERVIEW_PROVIDERS = {
    "proxmox",
    "kubernetes",
    "observability",
    "gitops_argocd",
    "ops_audit",
    "docker_compose",
    "edge_health",
    "storage_backup",
}


def test_all_nine_plugins_boot_and_serve_catalog_and_ui_assets() -> None:
    """All 9 official plugins resolve optional dependencies cleanly and boot together."""

    plugins_root = Path(__file__).resolve().parents[1] / "src" / "reliaforge_plugins" / "plugins"
    settings = AppSettings(
        environment="test",
        auth_mode="development",
        plugin_paths=str(plugins_root),
        plugin_entry_points=False,
        disabled_plugins=["demo", "runbook"],
    )
    app = create_app(settings)

    with TestClient(app) as client:
        catalog_resp = client.get("/api/v1/plugins")
        assert catalog_resp.status_code == 200
        plugins = {item["id"]: item for item in catalog_resp.json()["plugins"]}
        assert set(plugins) == ALL_OFFICIAL_PLUGINS

        for plugin_id, view in plugins.items():
            assert view["state"] == "running", f"{plugin_id} failed to reach running state"
            assert view["frontend"]["ui_mode"] == "esm"
            entry_url = view["frontend"]["entry_url"]
            assert entry_url is not None and entry_url.startswith(
                f"/api/v1/plugins/{plugin_id}/ui/entry.js?v="
            )
            asset_resp = client.get(entry_url)
            assert asset_resp.status_code == 200
            assert "text/javascript" in asset_resp.headers["content-type"]
            assert asset_resp.headers["x-content-type-options"] == "nosniff"
            assert "__RELIAFORGE_HOST__" in asset_resp.text

            style_url = view["frontend"]["style_url"]
            assert style_url is not None and style_url.startswith(
                f"/api/v1/plugins/{plugin_id}/ui/style.css?v="
            )
            style_resp = client.get(style_url)
            assert style_resp.status_code == 200
            assert "text/css" in style_resp.headers["content-type"]
            assert style_resp.headers["x-content-type-options"] == "nosniff"

        # infra_overview aggregates all 8 optional providers cleanly even when unconfigured
        snap_resp = client.get("/api/v1/plugins/infra_overview/snapshot")
        assert snap_resp.status_code == 200
        snap = snap_resp.json()
        provider_ids = {item["id"] for item in snap["providers"]}
        assert provider_ids == EXPECTED_OVERVIEW_PROVIDERS

        # New Wave 2 plugins report unconfigured summary cleanly on default boot
        for plugin_id in ("docker_compose", "edge_health", "storage_backup"):
            summary_resp = client.get(f"/api/v1/plugins/{plugin_id}/summary")
            assert summary_resp.status_code == 200
            assert summary_resp.json()["configured"] is False

        # ops_audit captures platform lifecycle event when restarting infra_overview
        restart_resp = client.post("/api/v1/plugins/infra_overview/restart")
        assert restart_resp.status_code == 200
        audit_resp = client.get("/api/v1/plugins/ops_audit/entries")
        assert audit_resp.status_code == 200
        actions = [entry["action_id"] for entry in audit_resp.json()["entries"]]
        assert any("restart" in act for act in actions)
