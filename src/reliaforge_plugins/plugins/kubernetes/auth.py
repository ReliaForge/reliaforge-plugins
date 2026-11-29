"""Kubernetes authentication loader supporting in-cluster ServiceAccount and kubeconfig."""

from __future__ import annotations

import base64
import os
import ssl
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

from .settings import KubernetesSettings


class KubeConfigError(RuntimeError):
    """Raised when Kubernetes auth/configuration cannot be loaded safely."""


class UnsupportedKubeAuthError(KubeConfigError):
    """Raised when a kubeconfig uses unsupported exec-credential or OIDC auth."""


@dataclass
class KubeAuthMaterial:
    """Resolved Kubernetes APIServer URL, dynamic token source, and TLS material."""

    server_url: str
    verify_tls: bool = True
    static_token: str | None = None
    token_file: Path | None = None
    ca_file: Path | None = None
    ca_pem_text: str | None = None
    client_cert_file: Path | None = None
    client_key_file: Path | None = None
    _temp_dir: tempfile.TemporaryDirectory[str] | None = None

    def read_bearer_token(self) -> str | None:
        """Read current bearer token, re-reading projected token files dynamically."""

        if self.token_file is not None:
            try:
                token = self.token_file.read_text(encoding="utf-8").strip()
            except OSError as exc:
                raise KubeConfigError("failed to read Kubernetes token file") from exc
            if not token:
                raise KubeConfigError("Kubernetes token file is empty")
            return token
        return self.static_token

    def ca_fingerprint(self) -> tuple[int, int] | None:
        """Return (st_mtime_ns, st_size) for ca_file to detect CA bundle rotation."""

        if self.ca_file is None:
            return None
        try:
            stat = self.ca_file.stat()
        except OSError:
            return None
        return (stat.st_mtime_ns, stat.st_size)

    def build_ssl_context(self) -> ssl.SSLContext:
        """Construct an SSLContext supporting custom CA, insecure TLS, and mTLS client certs."""

        if not self.verify_tls:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        elif self.ca_pem_text is not None:
            ctx = ssl.create_default_context(cadata=self.ca_pem_text)
        elif self.ca_file is not None:
            if not self.ca_file.is_file():
                raise KubeConfigError("Kubernetes CA bundle file does not exist")
            ctx = ssl.create_default_context(cafile=str(self.ca_file))
        else:
            ctx = ssl.create_default_context()

        if self.client_cert_file is not None and self.client_key_file is not None:
            ctx.load_cert_chain(
                certfile=str(self.client_cert_file),
                keyfile=str(self.client_key_file),
            )
        return ctx

    def websocket_ssl(self, ws_url: str) -> ssl.SSLContext | None:
        """Return an SSLContext only for wss:// URLs (websockets rejects ssl= on ws://)."""

        if not ws_url.startswith("wss://"):
            return None
        return self.build_ssl_context()

    def close(self) -> None:
        """Clean up transient certificate files created from inline kubeconfig data."""

        if self._temp_dir is not None:
            self._temp_dir.cleanup()
            self._temp_dir = None


def _decode_base64_field(raw: object, label: str) -> bytes:
    if not isinstance(raw, str) or not raw.strip():
        raise KubeConfigError(f"invalid base64 field in kubeconfig: {label}")
    try:
        return base64.b64decode(raw.strip(), validate=True)
    except ValueError as exc:
        raise KubeConfigError(f"invalid base64 encoding in kubeconfig: {label}") from exc


def _resolve_kube_path(raw_path: object, base_dir: Path) -> Path | None:
    if not isinstance(raw_path, str) or not raw_path.strip():
        return None
    candidate = Path(raw_path.strip())
    if not candidate.is_absolute():
        candidate = (base_dir / candidate).resolve()
    return candidate


def _find_named_section(
    entries: object,
    target_name: str,
    section_key: str,
) -> Mapping[str, Any] | None:
    if not target_name or not isinstance(entries, list):
        return None
    for item in entries:
        if not isinstance(item, Mapping):
            continue
        if item.get("name") != target_name:
            continue
        section = item.get(section_key)
        if isinstance(section, Mapping):
            return section
    return None


def _select_kubeconfig_context(
    raw: Mapping[str, Any],
    *,
    context_override: str = "",
) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    contexts = raw.get("contexts")
    clusters = raw.get("clusters")
    if not isinstance(contexts, list) or not isinstance(clusters, list):
        raise KubeConfigError("kubeconfig missing contexts or clusters")

    selected_name = context_override.strip() or str(raw.get("current-context") or "").strip()
    if not selected_name:
        raise KubeConfigError("kubeconfig current-context is empty and no context was configured")
    selected_context = _find_named_section(contexts, selected_name, "context")
    if selected_context is None:
        raise KubeConfigError(f"kubeconfig context not found: {selected_name}")

    cluster_name = str(selected_context.get("cluster") or "").strip()
    cluster_obj = _find_named_section(clusters, cluster_name, "cluster")
    if cluster_obj is None:
        raise KubeConfigError("kubeconfig cluster entry not found")

    user_name = str(selected_context.get("user") or "").strip()
    user_obj: Mapping[str, Any] = {}
    if user_name:
        found_user = _find_named_section(raw.get("users"), user_name, "user")
        if found_user is None:
            raise KubeConfigError("kubeconfig user entry not found")
        user_obj = found_user
    return cluster_obj, user_obj


def _extract_ca_material(
    settings: KubernetesSettings,
    cluster: Mapping[str, Any],
    base_dir: Path,
) -> tuple[Path | None, str | None]:
    if settings.ca_bundle_path is not None:
        return settings.ca_bundle_path, None
    if cluster.get("certificate-authority-data"):
        ca_bytes = _decode_base64_field(
            cluster["certificate-authority-data"],
            "certificate-authority-data",
        )
        return None, ca_bytes.decode("utf-8")
    if cluster.get("certificate-authority"):
        return _resolve_kube_path(cluster.get("certificate-authority"), base_dir), None
    return None, None


def _extract_client_certs(
    user: Mapping[str, Any],
    base_dir: Path,
) -> tuple[Path | None, Path | None, tempfile.TemporaryDirectory[str] | None]:
    if user.get("client-certificate-data") and user.get("client-key-data"):
        temp_dir = tempfile.TemporaryDirectory(prefix="rf-kube-mtls-")
        temp_root = Path(temp_dir.name)
        inline_cert = temp_root / "client.crt"
        inline_key = temp_root / "client.key"
        inline_cert.write_bytes(
            _decode_base64_field(user["client-certificate-data"], "client-certificate-data")
        )
        inline_key.write_bytes(_decode_base64_field(user["client-key-data"], "client-key-data"))
        return inline_cert, inline_key, temp_dir

    cert_file = _resolve_kube_path(user.get("client-certificate"), base_dir)
    key_file = _resolve_kube_path(user.get("client-key"), base_dir)
    if (cert_file is None) != (key_file is None):
        raise KubeConfigError("kubeconfig client certificate requires both cert and key")
    return cert_file, key_file, None


def _load_from_kubeconfig(
    settings: KubernetesSettings,
    kubeconfig_path: Path,
) -> KubeAuthMaterial:
    if not kubeconfig_path.is_file():
        raise KubeConfigError("configured kubeconfig file does not exist")
    try:
        parsed = yaml.safe_load(kubeconfig_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise KubeConfigError("failed to parse kubeconfig file") from exc
    if not isinstance(parsed, Mapping):
        raise KubeConfigError("kubeconfig root must be a mapping")

    cluster, user = _select_kubeconfig_context(parsed, context_override=settings.context)
    if "exec" in user or "auth-provider" in user:
        raise UnsupportedKubeAuthError(
            "kubeconfig exec-credential and OIDC auth providers are not supported"
        )

    server_url = (settings.api_url.strip() or str(cluster.get("server") or "").strip()).rstrip("/")
    parsed_url = urlsplit(server_url)
    if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
        raise KubeConfigError("kubeconfig server URL must use http or https")

    base_dir = kubeconfig_path.parent
    verify_tls = settings.verify_tls and not bool(cluster.get("insecure-skip-tls-verify", False))
    ca_file, ca_pem_text = _extract_ca_material(settings, cluster, base_dir)
    cert_file, key_file, temp_dir = _extract_client_certs(user, base_dir)
    static_token = str(user["token"]).strip() if isinstance(user.get("token"), str) else None
    token_file = _resolve_kube_path(user.get("tokenFile"), base_dir)

    return KubeAuthMaterial(
        server_url=server_url,
        verify_tls=verify_tls,
        static_token=static_token,
        token_file=token_file,
        ca_file=ca_file,
        ca_pem_text=ca_pem_text,
        client_cert_file=cert_file,
        client_key_file=key_file,
        _temp_dir=temp_dir,
    )


def _in_cluster_server_url(settings: KubernetesSettings) -> str:
    if settings.api_url.strip():
        return settings.api_url.strip().rstrip("/")
    host = os.environ.get("KUBERNETES_SERVICE_HOST", "").strip()
    port = os.environ.get("KUBERNETES_SERVICE_PORT", "443").strip() or "443"
    if host:
        formatted_host = f"[{host}]" if ":" in host and not host.startswith("[") else host
        return f"https://{formatted_host}:{port}"
    return "https://kubernetes.default.svc"


def load_kube_auth(settings: KubernetesSettings) -> KubeAuthMaterial | None:
    """Resolve Kubernetes auth from kubeconfig, in-cluster ServiceAccount, or api_url."""

    if settings.kubeconfig_path is not None:
        return _load_from_kubeconfig(settings, settings.kubeconfig_path)

    if settings.service_account_dir is not None:
        sa_token = settings.service_account_dir / "token"
        if sa_token.is_file():
            sa_ca = settings.service_account_dir / "ca.crt"
            ca_file = settings.ca_bundle_path or (sa_ca if sa_ca.is_file() else None)
            return KubeAuthMaterial(
                server_url=_in_cluster_server_url(settings),
                verify_tls=settings.verify_tls,
                token_file=sa_token,
                ca_file=ca_file,
            )

    if settings.api_url.strip():
        return KubeAuthMaterial(
            server_url=settings.api_url.strip().rstrip("/"),
            verify_tls=settings.verify_tls,
            ca_file=settings.ca_bundle_path,
        )

    return None
