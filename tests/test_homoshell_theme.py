"""Tests for the homoshell_theme plugin lifecycle and metadata endpoint."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from reliaforge.app import create_app
from reliaforge.config import AppSettings

PLUGINS_ROOT = Path(__file__).resolve().parent.parent / "src" / "reliaforge_plugins" / "plugins"


def _theme_settings() -> AppSettings:
    return AppSettings(
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=str(PLUGINS_ROOT),
        plugin_entry_points=False,
        enabled_plugins=["homoshell_theme"],
    )


def test_homoshell_theme_lifecycle_and_info_endpoint() -> None:
    app = create_app(_theme_settings())
    with TestClient(app) as client:
        catalog = client.get("/api/v1/plugins/homoshell_theme")
        assert catalog.status_code == 200
        payload = catalog.json()
        assert payload["state"] == "running"
        assert payload["frontend"]["ui_mode"] == "esm"
        assert payload["frontend"]["provides_themes"] == ["homoshell-pc98"]
        assert payload["health"] == {
            "status": "healthy",
            "details": {"theme": "homoshell-pc98"},
        }

        info = client.get("/api/v1/plugins/homoshell_theme/info")
        assert info.status_code == 200
        assert info.json() == {
            "plugin_id": "homoshell_theme",
            "theme_id": "homoshell-pc98",
            "label": "HomoShell PC-98",
            "label_zh": "HomoShell 复古终端",
            "css_class": "theme-homoshell-pc98",
        }

        stopped = client.post("/api/v1/plugins/homoshell_theme/stop")
        assert stopped.status_code == 200
        assert stopped.json()["state"] == "stopped"
        assert client.get("/api/v1/plugins/homoshell_theme/info").status_code == 503

        started = client.post("/api/v1/plugins/homoshell_theme/start")
        assert started.status_code == 200
        assert started.json()["state"] == "running"
        assert client.get("/api/v1/plugins/homoshell_theme/info").status_code == 200
