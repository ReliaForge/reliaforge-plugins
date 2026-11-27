# ReliaForge Official Plugins

[简体中文](README_CN.md)

This repository provides the official infrastructure, observability, GitOps, audit, and console
appearance plugins for [ReliaForge](https://reliaforge.dev/).

Plugins are packaged in a single Python distribution that exposes the `reliaforge.plugins` entry
point (`official = "reliaforge_plugins.plugins"`). Each plugin owns its manifest, settings, backend
API router, and optional pre-built Vite ESM console bundle under `ui/dist/`.

## Included plugins

- `ops_audit`: Append-only SQLite operation audit recorder and timeline view (`ops_audit.recorder`).
- `proxmox`: Read-only inventory, metrics, tasks, LXC console proxy, and guarded actions for Proxmox VE.
- `kubernetes`: Cluster workload inventory, sanitized resource previews, SSE pod logs, exec terminal, and guarded actions.
- `observability`: Read-only Prometheus metrics, Loki log queries, and Alertmanager alert/silence management.
- `gitops_argocd`: Argo CD application status, refresh, and guarded sync operations.
- `infra_overview`: Cross-provider topology summary, service catalog links, and console overview widgets.
- `homoshell_theme`: Optional retro console appearance theme (`homoshell-pc98`) without backend side effects.

## Installation

Install alongside [`reliaforge-backend`](https://github.com/SajoLuo/reliaforge-backend) in a Python
3.11+ environment:

```bash
python -m pip install "reliaforge-plugins[all]"
```

Or install only specific plugin extras (`ops-audit`, `proxmox`, `kubernetes`, `observability`,
`gitops-argocd`, `infra-overview`, `homoshell-theme`).

## Example environment settings

Plugin configuration uses the `RELIAFORGE_<PLUGIN_ID>_` prefix managed by ReliaForge:

```env
RELIAFORGE_OPS_AUDIT_DB_PATH=/var/lib/reliaforge/audit.sqlite3
RELIAFORGE_PROXMOX_API_URL=https://proxmox.example.com:8006/api2/json
RELIAFORGE_PROXMOX_TOKEN_ID=example-auditor@pve!reliaforge
RELIAFORGE_PROXMOX_TOKEN_SECRET=example-token-placeholder
RELIAFORGE_GITOPS_ARGOCD_ARGOCD_URL=https://argocd.example.com
RELIAFORGE_GITOPS_ARGOCD_API_TOKEN=example-token-placeholder
```

## Development and verification

Python shared utilities and plugin tests use `uv`:

```bash
python -m uv venv
source .venv/bin/activate  # On Windows PowerShell: .venv\Scripts\Activate.ps1
python -m uv pip install -e "../reliaforge-backend" -e ".[dev]"
python -m uv run --no-sync ruff check .
python -m uv run --no-sync mypy
python -m uv run --no-sync pytest
python -m uv run --no-sync python scripts/check_open_source_hygiene.py .
```

Frontend plugin bundles use npm workspaces (`src/reliaforge_plugins/plugins/*/ui`). During
parallel worktree development against `fe-core`, `package.json` references
`@reliaforge/plugin-sdk` via `file:../.worktrees/fe-core/packages/plugin-sdk`; update that path
to `file:../reliaforge-frontend/packages/plugin-sdk` (or a published registry version) once merged.

ReliaForge Plugins is licensed under the [MIT License](LICENSE).
