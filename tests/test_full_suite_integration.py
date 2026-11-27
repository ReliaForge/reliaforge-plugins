"""End-to-end integration test loading all 7 official plugins together in ReliaForge."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from reliaforge.app import create_app
from reliaforge.config import AppSettings

ALL_OFFICIAL_PLUGINS = {
    "gitops_argocd",
    "homoshell_theme",
    "infra_overview",
    "kubernetes",
    "observability",
    "ops_audit",
    "proxmox",
}


def test_all_seven_plugins_boot_and_serve_catalog_and_ui_assets() -> None:
    """All 7 plugins resolve optional dependencies cleanly and boot together."""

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
            if plugin_id == "homoshell_theme":
                assert "homoshell-pc98" in asset_resp.text
            else:
                assert "__RELIAFORGE_HOST__" in asset_resp.text

        # infra_overview aggregates all 5 optional providers cleanly even when unconfigured
        snap_resp = client.get("/api/v1/plugins/infra_overview/snapshot")
        assert snap_resp.status_code == 200
        snap = snap_resp.json()
        provider_ids = {item["id"] for item in snap["providers"]}
        assert provider_ids == {
            "proxmox",
            "kubernetes",
            "observability",
            "gitops_argocd",
            "ops_audit",
        }

        # ops_audit captures platform lifecycle event when restarting homoshell_theme
        restart_resp = client.post("/api/v1/plugins/homoshell_theme/restart")
        assert restart_resp.status_code == 200
        audit_resp = client.get("/api/v1/plugins/ops_audit/entries")
        assert audit_resp.status_code == 200
        actions = [entry["action_id"] for entry in audit_resp.json()["entries"]]
        assert any("restart" in act for act in actions)
