"""Validated configuration settings for the kubernetes plugin."""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import Field, field_validator
from reliaforge.plugins.settings import PluginSettings

from .models import KubeDeepLink


class KubernetesSettings(PluginSettings):
    """Runtime settings for Kubernetes API access, actions, logs, and exec."""

    cluster_name: str = Field(default="kubernetes", min_length=1, max_length=120)
    api_url: str = ""
    kubeconfig_path: Path | None = None
    context: str = ""
    service_account_dir: Path = Path("/var/run/secrets/kubernetes.io/serviceaccount")
    verify_tls: bool = True
    ca_bundle_path: Path | None = None
    read_only: bool = True
    allowed_action_namespaces: list[str] = Field(default_factory=list)
    enable_exec: bool = False
    exec_allowed_namespaces: list[str] = Field(default_factory=list)
    max_exec_sessions: int = Field(default=4, ge=1, le=32)
    exec_idle_timeout_seconds: float = Field(default=900.0, gt=0, le=7200)
    links_json: str = "[]"
    request_timeout_seconds: float = Field(default=10.0, gt=0, le=120)
    poll_interval_seconds: float = Field(default=30.0, gt=0, le=600)
    max_concurrency: int = Field(default=8, ge=1, le=64)

    @field_validator("kubeconfig_path", "ca_bundle_path", mode="before")
    @classmethod
    def _coerce_empty_path(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("api_url")
    @classmethod
    def _validate_api_url(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            return ""
        parsed = urlsplit(cleaned)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("api_url must use http or https with a valid host")
        return cleaned.rstrip("/")

    @field_validator("allowed_action_namespaces", "exec_allowed_namespaces")
    @classmethod
    def _reject_wildcard_namespaces(cls, values: list[str]) -> list[str]:
        cleaned: list[str] = []
        for item in values:
            ns = item.strip()
            if ns == "*" or "*" in ns:
                raise ValueError("wildcard namespaces are not permitted; specify exact namespaces")
            if ns:
                cleaned.append(ns)
        return cleaned

    @field_validator("links_json")
    @classmethod
    def _validate_links_json(cls, value: str) -> str:
        parsed = json.loads(value)
        if not isinstance(parsed, list):
            raise ValueError("links_json must be a JSON array")
        for item in parsed:
            KubeDeepLink.model_validate(item)
        return value

    def parsed_links(self) -> list[KubeDeepLink]:
        """Return validated external console links."""

        raw = json.loads(self.links_json)
        return [KubeDeepLink.model_validate(item) for item in raw]
