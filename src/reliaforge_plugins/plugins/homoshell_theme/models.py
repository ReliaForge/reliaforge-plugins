"""Response models for the homoshell_theme plugin."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ThemeInfoResponse(BaseModel):
    """Static metadata describing the registered console theme."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    plugin_id: str
    theme_id: str
    label: str
    label_zh: str
    css_class: str
