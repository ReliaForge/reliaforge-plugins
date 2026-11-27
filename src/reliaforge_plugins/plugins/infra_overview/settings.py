"""Validated runtime settings for the infra_overview plugin."""

from __future__ import annotations

import json
from typing import Self

from pydantic import Field, TypeAdapter, model_validator
from reliaforge.plugins.settings import PluginSettings

from .models import CatalogItemConfig, DeepLink

_CATALOG_ADAPTER = TypeAdapter(list[CatalogItemConfig])
_MAPPING_ADAPTER = TypeAdapter(dict[str, int])
_LINKS_ADAPTER = TypeAdapter(list[DeepLink])


class InfraOverviewSettings(PluginSettings):
    """Configuration scoped under RELIAFORGE_INFRA_OVERVIEW_*."""

    catalog_json: str = "[]"
    node_vm_mapping_json: str = "{}"
    platform_links_json: str = "[]"
    provider_timeout_seconds: float = Field(default=2.0, gt=0, le=30)

    @model_validator(mode="after")
    def validate_json_configs(self) -> Self:
        """Fail fast on invalid JSON catalog, mapping, or link definitions."""

        self.parsed_catalog()
        self.parsed_node_vm_mapping()
        self.parsed_platform_links()
        return self

    def parsed_catalog(self) -> tuple[CatalogItemConfig, ...]:
        """Parse and validate catalog_json entries."""

        raw = json.loads(self.catalog_json)
        if not isinstance(raw, list):
            raise ValueError("catalog_json must decode to a JSON list")
        return tuple(_CATALOG_ADAPTER.validate_python(raw))

    def parsed_node_vm_mapping(self) -> dict[str, int]:
        """Parse and validate k8s-node -> PVE VMID mapping."""

        raw = json.loads(self.node_vm_mapping_json)
        if not isinstance(raw, dict):
            raise ValueError("node_vm_mapping_json must decode to a JSON object")
        mapping = _MAPPING_ADAPTER.validate_python(raw)
        return {k.strip(): v for k, v in mapping.items() if k.strip()}

    def parsed_platform_links(self) -> tuple[DeepLink, ...]:
        """Parse and validate platform_links_json entries."""

        raw = json.loads(self.platform_links_json)
        if not isinstance(raw, list):
            raise ValueError("platform_links_json must decode to a JSON list")
        return tuple(_LINKS_ADAPTER.validate_python(raw))
