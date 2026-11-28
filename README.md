# ReliaForge plugins

[简体中文](README_CN.md)

Official infrastructure plugins for [ReliaForge](https://reliaforge.dev/), packaged as one Python distribution (`reliaforge.plugins` entry point) and published as an all-in-one container image at `ghcr.io/reliaforge/reliaforge:latest`.

## Quick start with Docker Compose

Save [`deploy/compose.yaml`](deploy/compose.yaml) and start:

```bash
docker compose -f deploy/compose.yaml up -d
```

Or pull directly:

```bash
docker pull ghcr.io/reliaforge/reliaforge:latest
```

## Included plugins

- `infra_overview` - home topology view, summary metrics, and service links across sibling plugins.
- `proxmox` - Proxmox VE host RRD graphs, storage pools, QEMU/LXC inventory, allowlisted power actions, and LXC web terminal.
- `kubernetes` - cluster nodes, workloads, pods, events, live SSE pod logs, container exec, and rolling restarts.
- `gitops_argocd` - Argo CD application sync status, Git revisions, resource trees, and manual sync triggers.
- `observability` - Prometheus metric queries, Loki log search, and Alertmanager alert silences.
- `ops_audit` - local SQLite audit log (`ops_audit.recorder`) shared across plugins.

## Python package installation

To install into an existing [`reliaforge-backend`](https://github.com/ReliaForge/reliaforge-backend) Python 3.11+ environment:

```bash
python -m pip install "reliaforge-plugins[all]"
```

Or install individual extras (`ops-audit`, `proxmox`, `kubernetes`, `observability`, `gitops-argocd`, `infra-overview`).

## Configuration

Settings use the `RELIAFORGE_<PLUGIN_ID>_` environment prefix:

```env
RELIAFORGE_OPS_AUDIT_DB_PATH=/data/audit.sqlite3
RELIAFORGE_PROXMOX_API_URL=https://proxmox.example.com:8006
RELIAFORGE_PROXMOX_TOKEN_ID=example-auditor@pve!reliaforge
RELIAFORGE_PROXMOX_TOKEN_SECRET=example-token-placeholder
RELIAFORGE_GITOPS_ARGOCD_ARGOCD_URL=https://argocd.example.com
RELIAFORGE_GITOPS_ARGOCD_API_TOKEN=example-token-placeholder
```

See the [deployment guide](https://docs.reliaforge.dev/guide/infrastructure-suite.html) for full environment options.

## Development

```bash
python -m uv venv
source .venv/bin/activate  # PowerShell: .venv\Scripts\Activate.ps1
python -m uv pip install -e "../reliaforge-backend" -e ".[dev]"
python -m uv run --no-sync ruff check .
python -m uv run --no-sync mypy
python -m uv run --no-sync pytest
python -m uv run --no-sync python scripts/check_open_source_hygiene.py .
```

Frontend workspace bundles live under `src/reliaforge_plugins/plugins/*/ui` and build with `npm run build`.

MIT License. See [LICENSE](LICENSE).
