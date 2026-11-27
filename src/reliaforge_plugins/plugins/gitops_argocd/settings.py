"""Validated runtime settings for the gitops_argocd plugin."""

from __future__ import annotations

from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator
from reliaforge.plugins.settings import PluginSettings


def _normalize_optional_http_url(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    parsed = urlsplit(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("URL must use http or https with a valid host")
    return cleaned.rstrip("/")


class GitOpsArgoCdSettings(PluginSettings):
    """Configuration scoped under RELIAFORGE_GITOPS_ARGOCD_*."""

    argocd_url: str | None = None
    api_token: SecretStr | None = Field(default=None, repr=False)
    argocd_web_url: str | None = None
    verify_tls: bool = True
    ca_bundle_path: str | None = None
    read_only: bool = True
    app_namespace: str = Field(default="argocd", min_length=1, max_length=63)
    allowed_action_apps: list[str] = Field(default_factory=list)
    query_timeout_seconds: float = Field(default=10.0, gt=0, le=120)
    poll_interval_seconds: float = Field(default=30.0, gt=0, le=3600)

    @field_validator("app_namespace")
    @classmethod
    def normalize_app_namespace(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("app_namespace must not be blank")
        return cleaned

    @field_validator("argocd_url", "argocd_web_url")
    @classmethod
    def validate_urls(cls, value: str | None) -> str | None:
        return _normalize_optional_http_url(value)

    @field_validator("ca_bundle_path")
    @classmethod
    def normalize_ca_bundle(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @field_validator("allowed_action_apps")
    @classmethod
    def validate_allowed_apps(cls, values: list[str]) -> list[str]:
        normalized: list[str] = []
        for raw in values:
            cleaned = raw.strip()
            if not cleaned:
                raise ValueError("allowed_action_apps must not contain blank entries")
            if "*" in cleaned:
                raise ValueError("wildcards are not allowed in allowed_action_apps")
            normalized.append(cleaned)
        return normalized

    @property
    def is_configured(self) -> bool:
        """Return whether an Argo CD API endpoint and bearer token are configured."""

        return (
            self.argocd_url is not None
            and self.api_token is not None
            and bool(self.api_token.get_secret_value().strip())
        )

    @property
    def effective_web_url(self) -> str:
        """Return the base URL used for external Argo CD UI deep links."""

        return self.argocd_web_url or self.argocd_url or ""
