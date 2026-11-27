"""Integration and unit tests for the kubernetes plugin."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import threading
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import websockets.asyncio.server
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from reliaforge.app import create_app
from reliaforge.config import AppSettings
from reliaforge.plugins.contract import PluginState
from reliaforge.plugins.manager import PluginManager
from starlette.websockets import WebSocketDisconnect

from reliaforge_plugins.plugins.kubernetes.auth import (
    KubeConfigError,
    UnsupportedKubeAuthError,
    load_kube_auth,
)
from reliaforge_plugins.plugins.kubernetes.settings import KubernetesSettings

PLUGINS_ROOT = Path(__file__).resolve().parent.parent / "src" / "reliaforge_plugins" / "plugins"


def _make_proxy_settings(*, enabled_plugins: list[str]) -> tuple[AppSettings, dict[str, str]]:
    shared_secret = "example-proxy-secret-value-at-least-32-chars"
    settings = AppSettings(
        environment="production",
        host="0.0.0.0",
        auth_mode="proxy",
        plugin_paths=str(PLUGINS_ROOT),
        plugin_entry_points=False,
        enabled_plugins=enabled_plugins,
        proxy_shared_secret=SecretStr(shared_secret),
        proxy_trusted_networks=["127.0.0.0/8"],
    )
    headers = {
        settings.proxy_identity_header: "sre-alice",
        settings.proxy_secret_header: shared_secret,
    }
    return settings, headers


def _k8s_get_fixtures() -> dict[str, Any]:
    return {
        "/api/v1/nodes": {
            "items": [
                {
                    "metadata": {
                        "name": "node-01",
                        "labels": {"node-role.kubernetes.io/control-plane": ""},
                    },
                    "status": {
                        "conditions": [{"type": "Ready", "status": "True"}],
                        "nodeInfo": {"kubeletVersion": "v1.35.5+k3s1"},
                        "addresses": [{"type": "InternalIP", "address": "198.51.100.10"}],
                        "capacity": {"cpu": "8", "memory": "16Gi"},
                    },
                }
            ]
        },
        "/apis/metrics.k8s.io/v1beta1/nodes": {
            "items": [
                {
                    "metadata": {"name": "node-01"},
                    "usage": {"cpu": "420m", "memory": "8000000000"},
                }
            ]
        },
        "/api/v1/namespaces": {
            "items": [
                {"metadata": {"name": "default"}, "status": {"phase": "Active"}},
                {"metadata": {"name": "kube-system"}, "status": {"phase": "Active"}},
            ]
        },
        "/api/v1/pods": {
            "items": [
                {
                    "metadata": {
                        "name": "web-abc",
                        "namespace": "default",
                        "creationTimestamp": "2026-11-01T00:00:00Z",
                    },
                    "spec": {"nodeName": "node-01", "containers": [{"name": "app"}]},
                    "status": {
                        "phase": "Running",
                        "podIP": "198.51.100.20",
                        "initContainerStatuses": [
                            {
                                "name": "init-db",
                                "lastState": {"terminated": {"finishedAt": "2026-11-27T17:00:00Z"}},
                                "state": {"waiting": {"reason": "CrashLoopBackOff"}},
                            }
                        ],
                        "containerStatuses": [
                            {
                                "ready": True,
                                "restartCount": 1,
                                "lastState": {"terminated": {"finishedAt": "2026-11-27T16:00:00Z"}},
                            }
                        ],
                    },
                },
                {
                    "metadata": {
                        "name": "nightly-job-1",
                        "namespace": "default",
                        "creationTimestamp": "2026-11-01T00:00:00Z",
                    },
                    "spec": {"nodeName": "node-01", "containers": [{"name": "job"}]},
                    "status": {
                        "phase": "Succeeded",
                        "containerStatuses": [{"ready": False, "restartCount": 0}],
                    },
                },
            ]
        },
        "/api/v1/namespaces/default/pods/web-abc": {
            "metadata": {"name": "web-abc", "namespace": "default"},
            "spec": {"containers": [{"name": "app"}]},
        },
        "/apis/apps/v1/deployments": {
            "items": [
                {
                    "metadata": {
                        "name": "web",
                        "namespace": "default",
                        "labels": {"argocd.argoproj.io/instance": "web"},
                        "creationTimestamp": "2026-11-01T00:00:00Z",
                    },
                    "spec": {
                        "replicas": 1,
                        "template": {
                            "spec": {"containers": [{"image": "registry.example.com/web:1.0"}]}
                        },
                    },
                    "status": {"readyReplicas": 1, "updatedReplicas": 1},
                }
            ]
        },
        "/apis/apps/v1/namespaces/default/deployments/web": {
            "metadata": {
                "name": "web",
                "namespace": "default",
                "labels": {"argocd.argoproj.io/instance": "web"},
                "managedFields": [{"manager": "argocd"}],
            },
            "spec": {"replicas": 1},
        },
        "/apis/apps/v1/statefulsets": {"items": []},
        "/apis/apps/v1/daemonsets": {"items": []},
        "/apis/batch/v1/cronjobs": {
            "items": [
                {
                    "metadata": {
                        "name": "nightly",
                        "namespace": "default",
                        "annotations": {
                            "argocd.argoproj.io/tracking-id": (
                                "nightly:batch/CronJob:default/nightly"
                            )
                        },
                        "creationTimestamp": "2026-11-01T00:00:00Z",
                    },
                    "spec": {
                        "suspend": False,
                        "jobTemplate": {
                            "spec": {
                                "template": {"spec": {"containers": [{"image": "busybox:1.37"}]}}
                            }
                        },
                    },
                    "status": {},
                }
            ]
        },
        "/apis/batch/v1/namespaces/default/cronjobs/nightly": {
            "metadata": {"name": "nightly", "namespace": "default"},
            "spec": {
                "jobTemplate": {
                    "metadata": {
                        "labels": {"team": "platform"},
                        "annotations": {"cronjob.example.com/owner": "sre"},
                    },
                    "spec": {
                        "template": {"spec": {"containers": [{"name": "job", "image": "busybox"}]}}
                    },
                }
            },
        },
        "/apis/batch/v1/jobs": {"items": []},
        "/api/v1/services": {
            "items": [
                {
                    "metadata": {"name": "web", "namespace": "default"},
                    "spec": {
                        "type": "ClusterIP",
                        "clusterIP": "198.51.100.30",
                        "ports": [{"port": 80, "protocol": "TCP"}],
                    },
                }
            ]
        },
        "/apis/gateway.networking.k8s.io/v1/httproutes": {
            "items": [
                {
                    "metadata": {"name": "web", "namespace": "default"},
                    "spec": {
                        "hostnames": ["web.example.com"],
                        "parentRefs": [{"namespace": "gateway-system", "name": "main"}],
                    },
                    "status": {
                        "parents": [{"conditions": [{"type": "Accepted", "status": "True"}]}]
                    },
                }
            ]
        },
        "/apis/cert-manager.io/v1/certificates": {
            "items": [
                {
                    "metadata": {"name": "tls", "namespace": "default"},
                    "status": {
                        "conditions": [{"type": "Ready", "status": "True"}],
                        "notAfter": "2027-02-01T00:00:00Z",
                    },
                }
            ]
        },
        "/api/v1/persistentvolumeclaims": {
            "items": [
                {
                    "metadata": {"name": "data", "namespace": "default"},
                    "spec": {"storageClassName": "local-path"},
                    "status": {"phase": "Bound", "capacity": {"storage": "10Gi"}},
                }
            ]
        },
        "/api/v1/events": {
            "items": [
                {
                    "metadata": {
                        "namespace": "default",
                        "creationTimestamp": "2026-11-27T12:00:00Z",
                    },
                    "type": "Warning",
                    "reason": "BackOff",
                    "involvedObject": {"kind": "Pod", "name": "web-abc"},
                    "message": "Back-off restarting container",
                    "count": 2,
                    "lastTimestamp": "2026-11-27T12:00:00Z",
                }
            ]
        },
        "/api/v1/namespaces/default/secrets/app-secret": {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {
                "name": "app-secret",
                "namespace": "default",
                "managedFields": [{"manager": "kubectl"}],
                "annotations": {
                    "kubectl.kubernetes.io/last-applied-configuration": (
                        '{"data":{"token":"cGxhaW50ZXh0LXNlY3JldA=="}}'
                    ),
                    "app.kubernetes.io/part-of": "web",
                },
            },
            "data": {"token": "cGxhaW50ZXh0LXNlY3JldA=="},
            "stringData": {"raw": "example-plaintext-secret"},
        },
    }


def _k8s_response_for_get(
    path: str,
    query: str,
    fixtures: dict[str, Any],
    *,
    accept_header: str = "",
    recorded_log_accepts: list[str] | None = None,
    disable_optional_crds: bool,
    fail_nodes: bool,
) -> httpx.Response:
    if fail_nodes and path == "/api/v1/nodes":
        return httpx.Response(503, json={"message": "unavailable"})
    if disable_optional_crds and (
        path.startswith("/apis/metrics.k8s.io/")
        or path.startswith("/apis/gateway.networking.k8s.io/")
        or path.startswith("/apis/cert-manager.io/")
    ):
        return httpx.Response(404, json={"reason": "NotFound"})
    if path == "/api/v1/namespaces/default/pods/web-abc/log":
        if recorded_log_accepts is not None:
            recorded_log_accepts.append(accept_header)
        if "text/plain" not in accept_header:
            return httpx.Response(406, json={"message": "Not Acceptable"})
        text = "line-1\nline-2\n" if "follow=true" in query else "hist-1\nhist-2\n"
        return httpx.Response(200, text=text)
    if path == "/api/v1/namespaces/default/pods":
        return httpx.Response(200, json=fixtures["/api/v1/pods"])
    if path in fixtures:
        return httpx.Response(200, json=fixtures[path])
    return httpx.Response(404, json={"reason": "NotFound"})


def _build_k8s_mock_transport(
    *,
    seen_tokens: list[str] | None = None,
    recorded_mutations: list[tuple[str, str, Any]] | None = None,
    recorded_log_accepts: list[str] | None = None,
    disable_optional_crds: bool = False,
    fail_nodes: bool = False,
) -> httpx.MockTransport:
    fixtures = _k8s_get_fixtures()
    tokens_log = seen_tokens if seen_tokens is not None else []
    mutations_log = recorded_mutations if recorded_mutations is not None else []

    def handler(request: httpx.Request) -> httpx.Response:
        auth = request.headers.get("authorization")
        if auth:
            tokens_log.append(auth)
        path = request.url.path
        if request.method == "GET":
            return _k8s_response_for_get(
                path,
                str(request.url.query),
                fixtures,
                accept_header=request.headers.get("accept", ""),
                recorded_log_accepts=recorded_log_accepts,
                disable_optional_crds=disable_optional_crds,
                fail_nodes=fail_nodes,
            )
        if request.method in {"PATCH", "DELETE", "POST"}:
            body = json.loads(request.content.decode("utf-8")) if request.content else None
            mutations_log.append((request.method, path, body))
            if path.endswith("/jobs"):
                return httpx.Response(201, json={"metadata": {"name": "nightly-manual-001"}})
            return httpx.Response(200, json={"status": "Success"})
        return httpx.Response(404, json={"reason": "NotFound"})

    return httpx.MockTransport(handler)


def _configure_sa_env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    read_only: bool = True,
    allowed_namespaces: list[str] | None = None,
    enable_exec: bool = False,
    exec_namespaces: list[str] | None = None,
) -> Path:
    sa_dir = tmp_path / "sa"
    sa_dir.mkdir(parents=True, exist_ok=True)
    token_file = sa_dir / "token"
    token_file.write_text("example-sa-token-v1", encoding="utf-8")

    monkeypatch.setenv("RELIAFORGE_KUBERNETES_CLUSTER_NAME", "homelab-k3s")
    monkeypatch.setenv("RELIAFORGE_KUBERNETES_API_URL", "https://k8s.example.com:6443")
    monkeypatch.setenv("RELIAFORGE_KUBERNETES_SERVICE_ACCOUNT_DIR", str(sa_dir))
    monkeypatch.setenv("RELIAFORGE_KUBERNETES_READ_ONLY", "true" if read_only else "false")
    monkeypatch.setenv(
        "RELIAFORGE_KUBERNETES_ALLOWED_ACTION_NAMESPACES",
        json.dumps(allowed_namespaces or []),
    )
    monkeypatch.setenv("RELIAFORGE_KUBERNETES_ENABLE_EXEC", "true" if enable_exec else "false")
    monkeypatch.setenv(
        "RELIAFORGE_KUBERNETES_EXEC_ALLOWED_NAMESPACES",
        json.dumps(exec_namespaces or []),
    )
    monkeypatch.setenv(
        "RELIAFORGE_KUBERNETES_LINKS_JSON",
        json.dumps([{"label": "Headlamp", "href": "https://ops.example.com"}]),
    )
    return token_file


def test_kubernetes_settings_rejects_wildcards_and_auth_loader_variants(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="wildcard namespaces"):
        KubernetesSettings(allowed_action_namespaces=["*"])
    with pytest.raises(ValidationError, match="wildcard namespaces"):
        KubernetesSettings(exec_allowed_namespaces=["default-*"])

    # Unconfigured returns None
    absent_sa = tmp_path / "no-sa"
    assert load_kube_auth(KubernetesSettings(service_account_dir=absent_sa)) is None

    # Kubeconfig exec-credential / OIDC raises safe UnsupportedKubeAuthError
    exec_kubeconfig = tmp_path / "exec-kubeconfig.yaml"
    exec_kubeconfig.write_text(
        json.dumps(
            {
                "current-context": "main",
                "clusters": [{"name": "c1", "cluster": {"server": "https://k8s.example.com:6443"}}],
                "contexts": [{"name": "main", "context": {"cluster": "c1", "user": "u1"}}],
                "users": [
                    {
                        "name": "u1",
                        "user": {"exec": {"command": "oidc-login", "apiVersion": "v1beta1"}},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(UnsupportedKubeAuthError, match="not supported"):
        load_kube_auth(
            KubernetesSettings(kubeconfig_path=exec_kubeconfig, service_account_dir=absent_sa)
        )

    # Kubeconfig with inline client cert/key creates temp files and cleans them up on close()
    cert_b64 = base64.b64encode(b"example-cert").decode("ascii")
    key_b64 = base64.b64encode(b"example-key").decode("ascii")
    cert_kubeconfig = tmp_path / "cert-kubeconfig.yaml"
    cert_kubeconfig.write_text(
        json.dumps(
            {
                "current-context": "main",
                "clusters": [
                    {
                        "name": "c1",
                        "cluster": {
                            "server": "https://kubernetes.default.svc",
                            "insecure-skip-tls-verify": True,
                        },
                    }
                ],
                "contexts": [{"name": "main", "context": {"cluster": "c1", "user": "u1"}}],
                "users": [
                    {
                        "name": "u1",
                        "user": {
                            "token": "example-kubeconfig-token",
                            "client-certificate-data": cert_b64,
                            "client-key-data": key_b64,
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    auth = load_kube_auth(
        KubernetesSettings(kubeconfig_path=cert_kubeconfig, service_account_dir=absent_sa)
    )
    assert auth is not None
    assert auth.read_bearer_token() == "example-kubeconfig-token"
    assert auth.client_cert_file is not None and auth.client_cert_file.is_file()
    temp_cert_path = auth.client_cert_file
    auth.close()
    assert not temp_cert_path.exists()


def test_kubernetes_unconfigured_starts_degraded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RELIAFORGE_KUBERNETES_SERVICE_ACCOUNT_DIR", str(tmp_path / "missing-sa"))
    settings, headers = _make_proxy_settings(enabled_plugins=["kubernetes"])
    with TestClient(create_app(settings), client=("127.0.0.1", 50000)) as client:
        catalog = client.get("/api/v1/plugins/kubernetes").json()
        assert catalog["state"] == "running"
        assert catalog["health"] == {"status": "degraded", "details": {"configured": False}}

        summary = client.get("/api/v1/plugins/kubernetes/summary", headers=headers).json()
        assert summary["configured"] is False
        assert summary["nodes"] == []
        assert (
            client.get("/api/v1/plugins/kubernetes/namespaces", headers=headers).status_code == 503
        )


def test_kubernetes_inventory_manifest_redaction_token_rotation_and_crd_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token_file = _configure_sa_env(
        monkeypatch,
        tmp_path,
        read_only=False,
        allowed_namespaces=["default"],
        enable_exec=True,
        exec_namespaces=["default"],
    )
    settings, headers = _make_proxy_settings(enabled_plugins=["ops_audit", "kubernetes"])
    seen_tokens: list[str] = []
    app = create_app(settings)
    kube_plugin: Any = app.state.plugin_manager._records["kubernetes"].instance
    assert kube_plugin is not None
    kube_plugin.http_transport = _build_k8s_mock_transport(seen_tokens=seen_tokens)

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        summary = client.get("/api/v1/plugins/kubernetes/summary", headers=headers).json()
        assert summary["cluster_name"] == "homelab-k3s"
        assert summary["links"] == [{"label": "Headlamp", "href": "https://ops.example.com"}]
        assert summary["nodes"][0]["cpu_usage_cores"] == 0.42
        assert summary["nodes"][0]["cpu_capacity_cores"] == 8.0
        assert summary["nodes"][0]["mem_usage_bytes"] == 8_000_000_000
        assert summary["counts"]["pods_running"] == 1
        assert summary["counts"]["pods_succeeded"] == 1
        assert summary["counts"]["pods_failed"] == 0
        assert summary["counts"]["pods_pending"] == 0
        assert summary["counts"]["pods_unhealthy"] == 1
        assert summary["counts"]["pods_total"] == 2

        # Rotate projected SA token on disk and verify subsequent request picks up new token!
        token_file.write_text("example-sa-token-v2", encoding="utf-8")
        namespaces = client.get("/api/v1/plugins/kubernetes/namespaces", headers=headers).json()
        ns_map = {n["name"]: n for n in namespaces["namespaces"]}
        assert ns_map["default"]["actions_allowed"] is True
        assert ns_map["kube-system"]["actions_allowed"] is False
        assert "Bearer example-sa-token-v1" in seen_tokens
        assert "Bearer example-sa-token-v2" in seen_tokens

        workloads = client.get(
            "/api/v1/plugins/kubernetes/workloads?namespace=&kind=",
            headers=headers,
        ).json()
        assert len(workloads["workloads"]) == 2
        assert workloads["workloads"][0]["gitops_managed"] is True
        assert workloads["workloads"][0]["gitops_app"] == "nightly"

        pods = client.get(
            "/api/v1/plugins/kubernetes/pods?namespace=default&label_selector=",
            headers=headers,
        ).json()
        pod_map = {p["name"]: p for p in pods["pods"]}
        assert pod_map["web-abc"]["exec_allowed"] is True
        assert pod_map["web-abc"]["delete_allowed"] is True
        assert pod_map["web-abc"]["last_terminated_at"] == "2026-11-27T17:00:00Z"
        assert pod_map["web-abc"]["waiting_reason"] == "CrashLoopBackOff"
        assert pod_map["nightly-job-1"]["phase"] == "Succeeded"
        assert pod_map["nightly-job-1"]["waiting_reason"] is None

        network = client.get("/api/v1/plugins/kubernetes/network", headers=headers).json()
        assert network["gateway_api_available"] is True
        assert network["cert_manager_available"] is True
        assert network["http_routes"][0]["accepted"] is True
        assert network["certificates"][0]["ready"] is True

        storage = client.get("/api/v1/plugins/kubernetes/storage", headers=headers).json()
        assert storage["pvcs"][0]["capacity"] == "10Gi"

        events = client.get(
            "/api/v1/plugins/kubernetes/events?namespace=&type=Warning&limit=50",
            headers=headers,
        ).json()
        assert events["events"][0]["reason"] == "BackOff"

        # Secret manifest strips .data, .stringData, managedFields, AND last-applied-configuration!
        secret_resp = client.get(
            "/api/v1/plugins/kubernetes/resources/Secret/default/app-secret/manifest",
            headers=headers,
        )
        assert secret_resp.status_code == 200
        secret_body = secret_resp.json()
        assert set(secret_body["redacted_fields"]) == {
            "metadata.managedFields",
            "metadata.annotations.kubectl.kubernetes.io/last-applied-configuration",
            "data",
            "stringData",
        }
        assert "cGxhaW50ZXh0LXNlY3JldA==" not in secret_resp.text
        assert "example-plaintext-secret" not in secret_resp.text
        assert secret_body["manifest"]["metadata"]["annotations"] == {
            "app.kubernetes.io/part-of": "web"
        }

        # Disallowed kind returns 400
        assert (
            client.get(
                "/api/v1/plugins/kubernetes/resources/CustomWidget/default/x/manifest",
                headers=headers,
            ).status_code
            == 400
        )

        # Graceful 404 fallback when metrics, Gateway API, and cert-manager CRDs are absent
        kube_plugin._service._client._http._client._transport = _build_k8s_mock_transport(
            disable_optional_crds=True
        )
        degraded_summary = client.get("/api/v1/plugins/kubernetes/summary", headers=headers).json()
        assert degraded_summary["nodes"][0]["cpu_usage_cores"] is None
        degraded_net = client.get("/api/v1/plugins/kubernetes/network", headers=headers).json()
        assert degraded_net["gateway_api_available"] is False
        assert degraded_net["cert_manager_available"] is False
        assert degraded_net["http_routes"] == []
        assert degraded_net["certificates"] == []

        # Capability interface check for infra_overview
        inv: Any = app.state.plugin_manager._services.get("kubernetes.inventory")
        loop = asyncio.new_event_loop()
        try:
            cap_sum = loop.run_until_complete(inv.get_summary())
            cap_wk = loop.run_until_complete(inv.list_workloads())
            cap_pods = loop.run_until_complete(inv.list_pods())
        finally:
            loop.close()
        assert cap_sum.counts.deployments == 1
        assert len(cap_wk) == 2
        assert len(cap_pods) == 2
        assert cap_pods[1].restarts == 1
        assert cap_pods[1].last_terminated_at == "2026-11-27T17:00:00Z"
        assert cap_pods[1].waiting_reason == "CrashLoopBackOff"


def test_kubernetes_logs_sse_and_guarded_actions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_sa_env(
        monkeypatch,
        tmp_path,
        read_only=False,
        allowed_namespaces=["default"],
    )
    settings, alice_headers = _make_proxy_settings(enabled_plugins=["ops_audit", "kubernetes"])
    bob_headers = {**alice_headers, settings.proxy_identity_header: "sre-bob"}
    mutations: list[tuple[str, str, Any]] = []
    log_accepts: list[str] = []

    app = create_app(settings)
    kube_plugin: Any = app.state.plugin_manager._records["kubernetes"].instance
    assert kube_plugin is not None
    kube_plugin.http_transport = _build_k8s_mock_transport(
        recorded_mutations=mutations,
        recorded_log_accepts=log_accepts,
    )
    kube_plugin.sse_ping_interval = 0.05

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        logs = client.get(
            "/api/v1/plugins/kubernetes/pods/default/web-abc/logs?tail_lines=50&previous=true",
            headers=alice_headers,
        )
        assert logs.status_code == 200
        assert logs.json()["container"] == "app"
        assert logs.json()["lines"] == ["hist-1", "hist-2"]
        assert (
            client.get(
                "/api/v1/plugins/kubernetes/pods/default/web-abc/logs?tail_lines=2001",
                headers=alice_headers,
            ).status_code
            == 422
        )

        # SSE stream emits log events and end event with no-cache headers
        sse_resp = client.get(
            "/api/v1/plugins/kubernetes/pods/default/web-abc/logs/stream",
            headers=alice_headers,
        )
        assert sse_resp.status_code == 200
        assert sse_resp.headers["cache-control"] == "no-cache"
        assert sse_resp.headers["x-accel-buffering"] == "no"
        assert "event: log" in sse_resp.text
        assert "line-1" in sse_resp.text
        assert "event: end" in sse_resp.text
        assert len(log_accepts) == 2
        assert all("text/plain" in header for header in log_accepts)

        # Disallowed namespace -> 403
        denied = client.post(
            "/api/v1/plugins/kubernetes/actions/preview",
            json={
                "action": "delete_pod",
                "namespace": "kube-system",
                "kind": "Pod",
                "name": "coredns-1",
            },
            headers=alice_headers,
        )
        assert denied.status_code == 403

        # Preview Argo CD managed deployment -> warning included
        preview = client.post(
            "/api/v1/plugins/kubernetes/actions/preview",
            json={
                "action": "scale",
                "namespace": "default",
                "kind": "Deployment",
                "name": "web",
                "replicas": 2,
            },
            headers=alice_headers,
        )
        assert preview.status_code == 200
        token = preview.json()["token"]
        assert any("gitops_self_heal_warning" in w for w in preview.json()["warnings"])

        # Actor mismatch rejected and token burned
        assert (
            client.post(
                "/api/v1/plugins/kubernetes/actions/execute",
                json={"token": token},
                headers=bob_headers,
            ).status_code
            == 409
        )
        assert (
            client.post(
                "/api/v1/plugins/kubernetes/actions/execute",
                json={"token": token},
                headers=alice_headers,
            ).status_code
            == 404
        )

        # Execute rollout_restart, scale, delete_pod, trigger_cronjob
        for req_body in (
            {
                "action": "rollout_restart",
                "namespace": "default",
                "kind": "Deployment",
                "name": "web",
            },
            {
                "action": "scale",
                "namespace": "default",
                "kind": "Deployment",
                "name": "web",
                "replicas": 3,
            },
            {"action": "delete_pod", "namespace": "default", "kind": "Pod", "name": "web-abc"},
            {
                "action": "trigger_cronjob",
                "namespace": "default",
                "kind": "CronJob",
                "name": "nightly",
            },
        ):
            pv = client.post(
                "/api/v1/plugins/kubernetes/actions/preview",
                json=req_body,
                headers=alice_headers,
            )
            assert pv.status_code == 200
            ex = client.post(
                "/api/v1/plugins/kubernetes/actions/execute",
                json={"token": pv.json()["token"]},
                headers=alice_headers,
            )
            assert ex.status_code == 200
            assert ex.json()["status"] == "succeeded"

        assert [m[0] for m in mutations] == ["PATCH", "PATCH", "DELETE", "POST"]

        # Re-verify allowlist on execute
        pv_revoked = client.post(
            "/api/v1/plugins/kubernetes/actions/preview",
            json={"action": "delete_pod", "namespace": "default", "kind": "Pod", "name": "web-abc"},
            headers=alice_headers,
        )
        assert pv_revoked.status_code == 200
        kube_plugin._service._settings.allowed_action_namespaces.clear()
        assert (
            client.post(
                "/api/v1/plugins/kubernetes/actions/execute",
                json={"token": pv_revoked.json()["token"]},
                headers=alice_headers,
            ).status_code
            == 403
        )

        # Fail-closed audit when ops_audit stops
        assert (
            client.post("/api/v1/plugins/ops_audit/stop", headers=alice_headers).status_code == 200
        )
        no_audit = client.post(
            "/api/v1/plugins/kubernetes/actions/preview",
            json={"action": "delete_pod", "namespace": "default", "kind": "Pod", "name": "web-abc"},
            headers=alice_headers,
        )
        assert no_audit.status_code == 503
        assert no_audit.json()["detail"] == "audit_unavailable"


@contextlib.asynccontextmanager
async def _local_k8s_exec_server(
    *,
    supported_subprotocol: str,
    received_frames: list[bytes],
    captured_headers: dict[str, str],
    captured_query: dict[str, list[str]],
    emit_exit_status: bool = False,
) -> AsyncIterator[str]:
    async def ws_handler(conn: websockets.asyncio.server.ServerConnection) -> None:
        if conn.request is not None:
            for key, val in conn.request.headers.items():
                captured_headers[key.lower()] = val
            parsed = urlsplit(conn.request.path)
            captured_query.update(parse_qs(parsed.query))

        await conn.send(b"\x01stdout-hello")
        await conn.send(b"\x02stderr-warn")
        if emit_exit_status:
            status_json = json.dumps(
                {
                    "status": "Failure",
                    "details": {"causes": [{"reason": "ExitCode", "message": "42"}]},
                }
            ).encode("utf-8")
            await conn.send(b"\x03" + status_json)
            await conn.close()
            return
        async for msg in conn:
            raw = msg if isinstance(msg, bytes) else str(msg).encode("utf-8")
            received_frames.append(raw)

    async with websockets.asyncio.server.serve(
        ws_handler,
        "127.0.0.1",
        0,
        subprotocols=[websockets.typing.Subprotocol(supported_subprotocol)],
    ) as server:
        sockets = list(server.sockets)
        port = sockets[0].getsockname()[1]
        yield f"ws://127.0.0.1:{port}"


def _run_k8s_ws_session(
    *,
    client: TestClient,
    kube_plugin: Any,
    headers: dict[str, str],
    subprotocol: str,
    emit_exit_status: bool,
) -> tuple[list[bytes], dict[str, str], dict[str, list[str]], list[Any]]:
    received_frames: list[bytes] = []
    captured_headers: dict[str, str] = {}
    captured_query: dict[str, list[str]] = {}
    ws_base_holder: list[str] = []
    loop = asyncio.new_event_loop()
    stop_event = asyncio.Event()

    async def _server_task() -> None:
        async with _local_k8s_exec_server(
            supported_subprotocol=subprotocol,
            received_frames=received_frames,
            captured_headers=captured_headers,
            captured_query=captured_query,
            emit_exit_status=emit_exit_status,
        ) as url:
            ws_base_holder.append(url)
            await stop_event.wait()

    thread = threading.Thread(target=loop.run_until_complete, args=(_server_task(),), daemon=True)
    thread.start()
    while not ws_base_holder:
        time.sleep(0.005)
    local_ws_base = ws_base_holder[0]

    original_exec_url = kube_plugin._service._client.exec_websocket_url

    def patched_exec_url(*, namespace: str, pod: str, container: str | None, shell: str) -> str:
        upstream = original_exec_url(
            namespace=namespace,
            pod=pod,
            container=container,
            shell=shell,
        )
        return f"{local_ws_base}{urlsplit(upstream).path}?{urlsplit(upstream).query}"

    kube_plugin._service._client.exec_websocket_url = patched_exec_url
    client_events: list[Any] = []
    try:
        with client.websocket_connect(
            "/api/v1/plugins/kubernetes/ws/pods/default/web-abc/exec?container=app&shell=/bin/sh",
            headers=headers,
        ) as ws:
            client_events.append(ws.receive_bytes())
            client_events.append(ws.receive_bytes())
            if emit_exit_status:
                client_events.append(ws.receive_json())
            else:
                ws.send_bytes(b"ls -la\n")
                ws.send_text('{"type":"resize","cols":120,"rows":36}')
                ws.send_text('{"type":"ping"}')
                client_events.append(ws.receive_json())
                time.sleep(0.03)
                ws.close()
                time.sleep(0.05)
    finally:
        kube_plugin._service._client.exec_websocket_url = original_exec_url
        loop.call_soon_threadsafe(stop_event.set)
        thread.join(timeout=2.0)
        loop.close()

    return received_frames, captured_headers, captured_query, client_events


def test_kubernetes_pod_exec_v5_v4_channels_guards_and_stop_1001(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_sa_env(
        monkeypatch,
        tmp_path,
        read_only=True,
        enable_exec=True,
        exec_namespaces=["default"],
    )
    settings, headers = _make_proxy_settings(enabled_plugins=["ops_audit", "kubernetes"])
    app = create_app(settings)
    kube_plugin: Any = app.state.plugin_manager._records["kubernetes"].instance
    assert kube_plugin is not None
    kube_plugin.http_transport = _build_k8s_mock_transport()

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        # Disallowed namespace & disallowed shell rejected with 1008
        for bad_url in (
            "/api/v1/plugins/kubernetes/ws/pods/kube-system/coredns/exec?shell=/bin/sh",
            "/api/v1/plugins/kubernetes/ws/pods/default/web-abc/exec?shell=/usr/bin/python3",
        ):
            with pytest.raises(WebSocketDisconnect) as denied:
                with client.websocket_connect(bad_url, headers=headers):
                    pass
            assert denied.value.code == 1008

        # v5.channel.k8s.io session: verifies resize, stdin, ping, close stdin 255.
        v5_frames, v5_headers, v5_query, v5_events = _run_k8s_ws_session(
            client=client,
            kube_plugin=kube_plugin,
            headers=headers,
            subprotocol="v5.channel.k8s.io",
            emit_exit_status=False,
        )
        assert v5_headers["authorization"] == "Bearer example-sa-token-v1"
        assert v5_query["command"] == ["/bin/sh"]
        assert v5_query["stderr"] == ["false"]
        assert v5_query["tty"] == ["true"]
        assert v5_events == [b"stdout-hello", b"stderr-warn", {"type": "pong"}]
        assert v5_frames[0] == b"\x04" + json.dumps({"Width": 80, "Height": 24}).encode("utf-8")
        assert b"\x00ls -la\n" in v5_frames
        assert b"\x04" + json.dumps({"Width": 120, "Height": 36}).encode("utf-8") in v5_frames
        assert b"\xff\x00" in v5_frames

        # v4.channel.k8s.io channel 3 status -> JSON {"type":"exit","code":42}, no channel 255.
        v4_frames, _, _, v4_events = _run_k8s_ws_session(
            client=client,
            kube_plugin=kube_plugin,
            headers=headers,
            subprotocol="v4.channel.k8s.io",
            emit_exit_status=True,
        )
        assert v4_events == [b"stdout-hello", b"stderr-warn", {"type": "exit", "code": 42}]
        assert b"\xff\x00" not in v4_frames

        # Fail-closed audit when ops_audit stops -> WS 1013
        assert client.post("/api/v1/plugins/ops_audit/stop", headers=headers).status_code == 200
        with pytest.raises(WebSocketDisconnect) as no_audit_ws:
            with client.websocket_connect(
                "/api/v1/plugins/kubernetes/ws/pods/default/web-abc/exec?shell=/bin/sh",
                headers=headers,
            ):
                pass
        assert no_audit_ws.value.code == 1013


async def test_kubernetes_stop_closes_active_exec_sessions_with_1001(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_sa_env(
        monkeypatch,
        tmp_path,
        read_only=True,
        enable_exec=True,
        exec_namespaces=["default"],
    )
    manager = PluginManager(
        (PLUGINS_ROOT,),
        operation_timeout_seconds=5.0,
        event_handler_timeout_seconds=1.0,
        enabled_plugins=["ops_audit", "kubernetes"],
    )
    manager.discover()
    manager.validate()
    kube = manager._records["kubernetes"].instance
    assert kube is not None
    cast(Any, kube).http_transport = _build_k8s_mock_transport()
    await manager.start_all()

    class _TrackedWs:
        def __init__(self) -> None:
            self.closed: list[tuple[int, str | None]] = []

        async def close(self, code: int = 1000, reason: str | None = None) -> None:
            self.closed.append((code, reason))

    tracked = _TrackedWs()
    cast(Any, kube).require_sessions().register(tracked, actor="alice", target="default/web-abc")
    await manager.stop_plugin("kubernetes", actor="alice")
    assert tracked.closed == [(1001, "Plugin stopping")]
    assert kube.state is PluginState.STOPPED
    await manager.stop_all()


def test_kubernetes_quantities_health_failure_action_validation_and_exec_idle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from reliaforge_plugins.plugins.kubernetes.service import parse_cpu_cores, parse_memory_bytes

    assert parse_cpu_cores("250000000n") == 0.25
    assert parse_cpu_cores("100000u") == 0.1
    assert parse_memory_bytes("512Mi") == 512 * 1024 * 1024
    assert parse_memory_bytes("2G") == 2 * 1000**3
    assert parse_memory_bytes("bad") == 0

    _configure_sa_env(
        monkeypatch,
        tmp_path,
        read_only=False,
        allowed_namespaces=["default"],
        enable_exec=True,
        exec_namespaces=["default"],
    )
    monkeypatch.setenv("RELIAFORGE_KUBERNETES_EXEC_IDLE_TIMEOUT_SECONDS", "0.05")
    settings, headers = _make_proxy_settings(enabled_plugins=["ops_audit", "kubernetes"])
    app = create_app(settings)
    kube_plugin: Any = app.state.plugin_manager._records["kubernetes"].instance
    assert kube_plugin is not None
    kube_plugin.http_transport = _build_k8s_mock_transport()
    kube_plugin.exec_idle_check_interval = 0.02

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        # Action shape validations -> 400
        for bad_req in (
            {"action": "scale", "namespace": "default", "kind": "Deployment", "name": "web"},
            {"action": "delete_pod", "namespace": "default", "kind": "Deployment", "name": "web"},
            {
                "action": "rollout_restart",
                "namespace": "default",
                "kind": "Pod",
                "name": "web-abc",
            },
            {
                "action": "trigger_cronjob",
                "namespace": "default",
                "kind": "Deployment",
                "name": "web",
            },
        ):
            assert (
                client.post(
                    "/api/v1/plugins/kubernetes/actions/preview",
                    json=bad_req,
                    headers=headers,
                ).status_code
                == 400
            )

        # Health poll failure moves to degraded without leaking URL/secrets
        kube_plugin._service._client._http._client._transport = _build_k8s_mock_transport(
            fail_nodes=True
        )
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(kube_plugin._service.refresh_health())
        finally:
            loop.close()
        health = client.get("/api/v1/plugins/kubernetes").json()["health"]
        assert health["status"] == "degraded"
        assert "k8s.example.com" not in json.dumps(health)

        # Idle timeout on Pod Exec WS
        class _QuietK8sWs:
            subprotocol = "v5.channel.k8s.io"

            async def send(self, _: object) -> None:
                return None

            def __aiter__(self) -> _QuietK8sWs:
                return self

            async def __anext__(self) -> bytes:
                await asyncio.sleep(5)
                raise StopAsyncIteration

            async def close(self) -> None:
                return None

        async def quiet_connect(*_args: Any, **_kwargs: Any) -> _QuietK8sWs:
            return _QuietK8sWs()

        kube_plugin.ws_connect = quiet_connect
        with client.websocket_connect(
            "/api/v1/plugins/kubernetes/ws/pods/default/web-abc/exec?shell=/bin/bash",
            headers=headers,
        ) as ws:
            assert ws.receive_json() == {"type": "error", "reason": "session_idle_timeout"}


def test_kubernetes_audit_fixes_kubeconfig_wss_tls_ca_rotation_sse_cronjob_events(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import ssl

    from reliaforge_plugins.plugins.kubernetes.client import KubernetesClient

    absent_sa = tmp_path / "absent-sa"

    # 1. Strict kubeconfig context matching: empty current-context fails; settings.context works.
    strict_kubeconfig = tmp_path / "strict-kubeconfig.yaml"
    strict_kubeconfig.write_text(
        json.dumps(
            {
                "current-context": "",
                "clusters": [
                    {
                        "name": "c-prod",
                        "cluster": {
                            "server": "https://k8s.example.com:6443",
                            "insecure-skip-tls-verify": True,
                        },
                    }
                ],
                "contexts": [{"name": "prod", "context": {"cluster": "c-prod", "user": "u-prod"}}],
                "users": [{"name": "u-prod", "user": {"token": "example-strict-token"}}],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(KubeConfigError, match="current-context is empty"):
        load_kube_auth(
            KubernetesSettings(kubeconfig_path=strict_kubeconfig, service_account_dir=absent_sa)
        )
    selected_auth = load_kube_auth(
        KubernetesSettings(
            kubeconfig_path=strict_kubeconfig,
            context="prod",
            service_account_dir=absent_sa,
        )
    )
    assert selected_auth is not None
    # 2. wss:// unverified SSLContext returns SSLContext(CERT_NONE), NEVER ssl=False!
    ws_ssl = selected_auth.websocket_ssl("wss://k8s.example.com:6443/api/v1/pods/exec")
    assert isinstance(ws_ssl, ssl.SSLContext)
    assert ws_ssl.verify_mode == ssl.CERT_NONE
    assert ws_ssl.check_hostname is False

    # Missing cluster/user fails instead of falling back.
    bad_cluster_kc = tmp_path / "bad-cluster.yaml"
    bad_cluster_kc.write_text(
        json.dumps(
            {
                "current-context": "prod",
                "clusters": [{"name": "other", "cluster": {"server": "https://k8s.example.com"}}],
                "contexts": [{"name": "prod", "context": {"cluster": "missing", "user": "u"}}],
                "users": [{"name": "u", "user": {"token": "example-token"}}],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(KubeConfigError, match="cluster entry not found"):
        load_kube_auth(
            KubernetesSettings(kubeconfig_path=bad_cluster_kc, service_account_dir=absent_sa)
        )

    # 3. Safe CA rotation retires old client, then closes all in aclose().
    ca_file = tmp_path / "ca.crt"
    ca_file.write_text("initial", encoding="utf-8")
    sa_dir = tmp_path / "sa-rot"
    sa_dir.mkdir()
    (sa_dir / "token").write_text("example-sa-token", encoding="utf-8")
    rot_settings = KubernetesSettings(
        api_url="https://k8s.example.com:6443",
        service_account_dir=sa_dir,
        ca_bundle_path=ca_file,
    )
    rot_auth = load_kube_auth(rot_settings)
    assert rot_auth is not None
    # Avoid real TLS parsing of dummy CA text by stubbing _create_bounded_client cleanly.
    created_clients: list[Any] = []
    from reliaforge_plugins._shared.http import BoundedClient

    class _CountingClient(KubernetesClient):
        def _create_bounded_client(self) -> BoundedClient:
            raw = httpx.AsyncClient(
                base_url="https://k8s.example.com:6443",
                transport=_build_k8s_mock_transport(),
            )
            bounded = BoundedClient(raw)
            created_clients.append(bounded)
            return bounded

    k8s_client = _CountingClient(rot_settings, rot_auth)
    first_bounded = created_clients[0]
    ca_file.write_text("rotated-ca-bundle-content", encoding="utf-8")
    loop = asyncio.new_event_loop()
    try:
        swapped = loop.run_until_complete(k8s_client._ensure_current_client())
        assert swapped is created_clients[1]
        assert first_bounded in k8s_client._retired_clients
        assert first_bounded.client.is_closed is False
        loop.run_until_complete(k8s_client.aclose())
        assert first_bounded.client.is_closed is True
        assert created_clients[1].client.is_closed is True
    finally:
        loop.close()

    # 4. End-to-end checks: SSE default container, series.lastObservedTime,
    #    CronJob jobTemplate.metadata, oversized target rejection, and pre-mutation audit.
    _configure_sa_env(
        monkeypatch,
        tmp_path,
        read_only=False,
        allowed_namespaces=["default"],
    )
    settings, headers = _make_proxy_settings(enabled_plugins=["ops_audit", "kubernetes"])
    captured_log_queries: list[str] = []
    captured_mutations: list[tuple[str, str, Any]] = []

    def audit_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/events":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "metadata": {"namespace": "default"},
                            "type": "Normal",
                            "reason": "Pulled",
                            "involvedObject": {"kind": "Pod", "name": "web-abc"},
                            "message": "Pulled image",
                            "series": {"count": 4, "lastObservedTime": "2026-11-27T13:45:00Z"},
                            "eventTime": "2026-11-27T13:00:00Z",
                        }
                    ]
                },
            )
        if request.url.path == "/api/v1/namespaces/default/pods/web-abc/log":
            captured_log_queries.append(str(request.url.query))
        return _build_k8s_mock_transport(recorded_mutations=captured_mutations).handler(request)

    app = create_app(settings)
    kube_plugin: Any = app.state.plugin_manager._records["kubernetes"].instance
    assert kube_plugin is not None
    kube_plugin.http_transport = httpx.MockTransport(audit_handler)

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        # series.lastObservedTime preferred over eventTime
        ev_resp = client.get("/api/v1/plugins/kubernetes/events", headers=headers).json()
        assert ev_resp["events"][0]["last_seen"] == "2026-11-27T13:45:00Z"
        assert ev_resp["events"][0]["count"] == 4

        # stream_pod_logs resolves default container=app when container omitted
        sse_resp = client.get(
            "/api/v1/plugins/kubernetes/pods/default/web-abc/logs/stream",
            headers=headers,
        )
        assert sse_resp.status_code == 200
        assert any("container=app" in q for q in captured_log_queries)

        # Oversized target (> 256 chars) rejected at preview
        oversized = client.post(
            "/api/v1/plugins/kubernetes/actions/preview",
            json={
                "action": "delete_pod",
                "namespace": "default",
                "kind": "Pod",
                "name": "p" * 250,
            },
            headers=headers,
        )
        assert oversized.status_code == 400

        # CronJob trigger preserves jobTemplate.metadata.labels and annotations
        pv_cj = client.post(
            "/api/v1/plugins/kubernetes/actions/preview",
            json={
                "action": "trigger_cronjob",
                "namespace": "default",
                "kind": "CronJob",
                "name": "nightly",
            },
            headers=headers,
        )
        assert pv_cj.status_code == 200
        ex_cj = client.post(
            "/api/v1/plugins/kubernetes/actions/execute",
            json={"token": pv_cj.json()["token"]},
            headers=headers,
        )
        assert ex_cj.status_code == 200
        job_post_body = captured_mutations[-1][2]
        assert job_post_body["metadata"]["labels"] == {"team": "platform"}
        assert job_post_body["metadata"]["annotations"] == {
            "cronjob.example.com/owner": "sre",
            "cronjob.kubernetes.io/instantiate": "manual",
        }

        # Pre-mutation audit write failure aborts BEFORE touching K8s upstream (returns 503)!
        pv_fail = client.post(
            "/api/v1/plugins/kubernetes/actions/preview",
            json={
                "action": "delete_pod",
                "namespace": "default",
                "kind": "Pod",
                "name": "web-abc",
            },
            headers=headers,
        )
        assert pv_fail.status_code == 200
        mutations_before = len(captured_mutations)
        audit_plugin: Any = app.state.plugin_manager._records["ops_audit"].instance
        assert audit_plugin is not None

        async def broken_record(_entry: Any) -> Any:
            raise RuntimeError("sqlite disk full")

        audit_plugin._service.record = broken_record
        failed_exec = client.post(
            "/api/v1/plugins/kubernetes/actions/execute",
            json={"token": pv_fail.json()["token"]},
            headers=headers,
        )
        assert failed_exec.status_code == 503
        assert failed_exec.json()["detail"] == "audit_unavailable"
        assert len(captured_mutations) == mutations_before
