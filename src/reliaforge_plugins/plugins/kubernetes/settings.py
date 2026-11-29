"""Validated configuration settings for the kubernetes plugin."""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator
from reliaforge.plugins.settings import PluginSettings

from reliaforge_plugins._shared.targets import parse_targets_json

from .models import KubeDeepLink

_TARGET_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"


def _coerce_empty_path_value(value: object) -> object:
    if isinstance(value, str) and not value.strip():
        return None
    return value


def _validate_http_api_url(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        return ""
    parsed = urlsplit(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("api_url must use http or https with a valid host")
    return cleaned.rstrip("/")


def _clean_exact_names(values: list[str], *, entity: str) -> list[str]:
    cleaned: list[str] = []
    for item in values:
        name = item.strip()
        if name == "*" or "*" in name:
            raise ValueError(f"wildcard {entity} are not permitted; specify exact {entity}")
        if name:
            cleaned.append(name)
    return cleaned


def _validate_links_json_text(value: str) -> str:
    parsed = json.loads(value)
    if not isinstance(parsed, list):
        raise ValueError("links_json must be a JSON array")
    for item in parsed:
        KubeDeepLink.model_validate(item)
    return value


class KubernetesTargetConfig(BaseModel):
    """Configuration for one named Kubernetes cluster target."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(min_length=1, max_length=64, pattern=_TARGET_ID_PATTERN)
    label: str = Field(default="", max_length=120)
    cluster_name: str = Field(default="", max_length=120)
    api_url: str = ""
    kubeconfig_path: Path | None = None
    context: str = ""
    service_account_dir: Path | None = None
    verify_tls: bool = True
    ca_bundle_path: Path | None = None
    read_only: bool = True
    allowed_action_namespaces: list[str] = Field(default_factory=list)
    allowed_maintenance_nodes: list[str] = Field(default_factory=list)
    enable_exec: bool = False
    exec_allowed_namespaces: list[str] = Field(default_factory=list)
    links_json: str = "[]"
    is_default: bool = False

    @field_validator("id", mode="before")
    @classmethod
    def _strip_id(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("kubeconfig_path", "ca_bundle_path", "service_account_dir", mode="before")
    @classmethod
    def _coerce_empty_path(cls, value: object) -> object:
        return _coerce_empty_path_value(value)

    @field_validator("api_url")
    @classmethod
    def _validate_api_url(cls, value: str) -> str:
        return _validate_http_api_url(value)

    @field_validator("allowed_action_namespaces", "exec_allowed_namespaces")
    @classmethod
    def _reject_wildcard_namespaces(cls, values: list[str]) -> list[str]:
        return _clean_exact_names(values, entity="namespaces")

    @field_validator("allowed_maintenance_nodes")
    @classmethod
    def _reject_wildcard_nodes(cls, values: list[str]) -> list[str]:
        return _clean_exact_names(values, entity="node names")

    @field_validator("links_json")
    @classmethod
    def _validate_links_json(cls, value: str) -> str:
        return _validate_links_json_text(value)


class KubernetesSettings(PluginSettings):
    """Runtime settings for Kubernetes API access, actions, logs, and exec."""

    cluster_name: str = Field(default="kubernetes", min_length=1, max_length=120)
    api_url: str = ""
    kubeconfig_path: Path | None = None
    context: str = ""
    service_account_dir: Path | None = Path("/var/run/secrets/kubernetes.io/serviceaccount")
    verify_tls: bool = True
    ca_bundle_path: Path | None = None
    read_only: bool = True
    allowed_action_namespaces: list[str] = Field(default_factory=list)
    allowed_maintenance_nodes: list[str] = Field(default_factory=list)
    enable_exec: bool = False
    exec_allowed_namespaces: list[str] = Field(default_factory=list)
    max_exec_sessions: int = Field(default=4, ge=1, le=32)
    exec_idle_timeout_seconds: float = Field(default=900.0, gt=0, le=7200)
    links_json: str = "[]"
    targets: str | None = None
    targets_json: str = "[]"
    request_timeout_seconds: float = Field(default=10.0, gt=0, le=120)
    poll_interval_seconds: float = Field(default=30.0, gt=0, le=600)
    max_concurrency: int = Field(default=8, ge=1, le=64)

    @field_validator("kubeconfig_path", "ca_bundle_path", "service_account_dir", mode="before")
    @classmethod
    def _coerce_empty_path(cls, value: object) -> object:
        return _coerce_empty_path_value(value)

    @field_validator("api_url")
    @classmethod
    def _validate_api_url(cls, value: str) -> str:
        return _validate_http_api_url(value)

    @field_validator("allowed_action_namespaces", "exec_allowed_namespaces")
    @classmethod
    def _reject_wildcard_namespaces(cls, values: list[str]) -> list[str]:
        return _clean_exact_names(values, entity="namespaces")

    @field_validator("allowed_maintenance_nodes")
    @classmethod
    def _reject_wildcard_nodes(cls, values: list[str]) -> list[str]:
        return _clean_exact_names(values, entity="node names")

    @field_validator("links_json")
    @classmethod
    def _validate_links_json(cls, value: str) -> str:
        return _validate_links_json_text(value)

    @field_validator("targets", "targets_json")
    @classmethod
    def _validate_targets_json(cls, value: str | None) -> str | None:
        if value is not None:
            parse_targets_json(value, KubernetesTargetConfig)
        return value

    def parsed_links(self) -> list[KubeDeepLink]:
        """Return validated external console links."""

        raw = json.loads(self.links_json)
        return [KubeDeepLink.model_validate(item) for item in raw]

    def parsed_targets(self) -> list[KubernetesTargetConfig]:
        """Return validated multi-cluster target configurations."""

        if self.targets is not None and self.targets.strip() and self.targets.strip() != "[]":
            return parse_targets_json(self.targets, KubernetesTargetConfig)
        return parse_targets_json(self.targets_json, KubernetesTargetConfig)

    def for_target(self, target: KubernetesTargetConfig) -> KubernetesSettings:
        """Build an isolated single-cluster settings instance for ``target``."""

        resolved_name = target.cluster_name.strip() or target.label.strip() or target.id
        return KubernetesSettings(
            cluster_name=resolved_name,
            api_url=target.api_url,
            kubeconfig_path=target.kubeconfig_path,
            context=target.context,
            service_account_dir=target.service_account_dir,
            verify_tls=target.verify_tls,
            ca_bundle_path=target.ca_bundle_path,
            read_only=target.read_only,
            allowed_action_namespaces=list(target.allowed_action_namespaces),
            allowed_maintenance_nodes=list(target.allowed_maintenance_nodes),
            enable_exec=target.enable_exec,
            exec_allowed_namespaces=list(target.exec_allowed_namespaces),
            max_exec_sessions=self.max_exec_sessions,
            exec_idle_timeout_seconds=self.exec_idle_timeout_seconds,
            links_json=target.links_json,
            targets=None,
            targets_json="[]",
            request_timeout_seconds=self.request_timeout_seconds,
            poll_interval_seconds=self.poll_interval_seconds,
            max_concurrency=self.max_concurrency,
        )
