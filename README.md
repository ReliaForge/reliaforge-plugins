# ReliaForge plugins

[简体中文](README_CN.md)

Official infrastructure, observability, GitOps, and audit plugins for [ReliaForge](https://reliaforge.dev/), packaged as one Python distribution (`reliaforge.plugins` entry point) and published as an all-in-one container image at `ghcr.io/reliaforge/reliaforge:latest`.

## Quick start with Docker Compose

Run the container stack from [`deploy/compose.yaml`](deploy/compose.yaml):

```bash
docker compose -f deploy/compose.yaml up -d
```

Or pull the image directly:

```bash
docker pull ghcr.io/reliaforge/reliaforge:latest
```

For a repeatable deployment, use the image digest in the [release notes](https://github.com/ReliaForge/reliaforge-plugins/releases). All three version tags (`X.Y.Z`, `vX.Y.Z` and `sha-<short-commit>`) should resolve to that digest starting with v0.2.1. Check with `docker buildx imagetools inspect ghcr.io/reliaforge/reliaforge:0.2.1`. If the digest differs, stop the rollout and check the release workflow. The `latest` tag follows the newest stable release.

The container serves the frontend console, FastAPI backend, and all nine official plugins on port `8000`. Set a 32+ character `RELIAFORGE_PROXY_SHARED_SECRET` and your reverse proxy network in `RELIAFORGE_PROXY_TRUSTED_NETWORKS` before exposing it.

## Included plugins

- `infra_overview` - 8-provider status cockpit (`proxmox`, `kubernetes`, `observability`, `gitops_argocd`, `ops_audit`, `docker_compose`, `edge_health`, `storage_backup`), cross-layer host-to-node topology, and service links.
- `proxmox` - Proxmox VE host RRD graphs, storage pools, QEMU/LXC inventory, snapshots, vzdump/PBS backup status, disk SMART health, QEMU Guest Agent info, allowlisted power actions, and LXC web terminal.
- `kubernetes` - multi-cluster target switching, node maintenance (`cordon`, `uncordon`, `drain`), workloads, pods, pod crash diagnostics, single-pod and multi-pod SSE logs, Pod Exec terminal, and rolling restarts.
- `docker_compose` - Compose stack inventory, Compose file vs. container config diff, container inspection, SSE logs, allowlisted lifecycle actions, and Container Exec terminal.
- `gitops_argocd` - Argo CD application sync status, live vs. desired manifest diff, revision history, resource trees, and guarded sync or rollback.
- `observability` - Prometheus metrics, read-only PromQL explorer, scrape targets, and rules; Loki log search (auto-detecting stream `level` vs. Loki 3.x `detected_level`) and volume histograms; Tempo trace waterfall; Cilium Hubble eBPF Service Flow Map (`GET /flows/map` with automatic Kubernetes + Tempo fallback); Alertmanager silences; and cross-layer alert correlation.
- `edge_health` - HTTP/TCP endpoint probes, TLS certificate expiry checks, and DNS record verification.
- `storage_backup` - mountpoint integrity checks, storage pool capacity, backup freshness SLA checks, and automatic Proxmox VE federation (storage pools, physical disk SMART status, and `vzdump` backup SLAs when `proxmox` is configured).
- `ops_audit` - append-only SQLite audit log (`ops_audit.recorder`) with filtered search, JSONL/CSV export, and outbound webhooks (`json`, `slack`, `feishu`, `discord`, `telegram`).

## Schema runbook examples

[`examples/runbooks/`](examples/runbooks/README.md) provides three zero-build `ui_mode: "schema"` runbook plugins with typed Pydantic forms, RBAC minimum roles, single-use confirmation tokens, and SSE log streaming:

- `dns_cache_ops` - system DNS lookup comparison (`dns.lookup_compare`), multi-resolver propagation check (`dns.multi_resolver_compare`), and direct UDP/TCP DNS RTT probe (`dns.authoritative_latency`).
- `endpoint_triage` - HTTP redirect chain and security header probe (`endpoint.http_probe`), TLS handshake and certificate check (`endpoint.tls_inspect`), and TCP connect latency (`endpoint.tcp_latency`).
- `backup_verify` - backup freshness check (`backup.check_freshness`), `SHA256SUMS` verification (`backup.verify_checksums`), SHA-256 digest audit (`backup.checksum_audit`), and live Proxmox `vzdump` SLA check (`backup.proxmox_sla_check`).

Load them alongside the official plugins with `RELIAFORGE_PLUGIN_PATHS`:

```bash
export RELIAFORGE_PLUGIN_PATHS=./examples/runbooks
reliaforge
```

## Python package installation

Install into an existing [`reliaforge-backend`](https://github.com/ReliaForge/reliaforge-backend) Python 3.11+ environment:

```bash
python -m pip install "reliaforge-plugins[all]"
```

Or install individual extras: `ops-audit`, `proxmox`, `kubernetes`, `docker-compose`, `observability`, `gitops-argocd`, `edge-health`, `storage-backup`, `infra-overview`.

## Configuration

Platform settings use the `RELIAFORGE_` prefix and plugin settings use `RELIAFORGE_<PLUGIN_ID>_`:

```env
# 3-tier proxy RBAC (viewer / operator / admin)
RELIAFORGE_PROXY_GROUPS_HEADER=X-ReliaForge-Groups
RELIAFORGE_RBAC_OPERATOR_GROUPS=["sre-operators"]
RELIAFORGE_RBAC_ADMIN_GROUPS=["sre-admins"]

# Ops Audit SQLite store and webhook
RELIAFORGE_OPS_AUDIT_DB_PATH=/data/audit.sqlite3
RELIAFORGE_OPS_AUDIT_WEBHOOK_URL=https://hooks.example.com/services/replace-with-webhook-path
RELIAFORGE_OPS_AUDIT_WEBHOOK_FORMAT=json

# Docker Compose, Edge Health, and Storage & Backup
RELIAFORGE_DOCKER_COMPOSE_API_URL=unix:///var/run/docker.sock
RELIAFORGE_EDGE_HEALTH_TARGETS_JSON=[{"id":"api","name":"Public API","kind":"http","url":"https://api.example.com/healthz","expected_status":200}]
RELIAFORGE_STORAGE_BACKUP_MOUNTPOINTS_JSON=[{"id":"nas","name":"Backup NAS","path":"/mnt/backups","kind":"nfs","warn_percent":80,"critical_percent":90}]

# Proxmox VE, Argo CD, and Observability (Prometheus, Loki, Alertmanager, Tempo, Hubble eBPF)
RELIAFORGE_PROXMOX_API_URL=https://proxmox.example.com:8006
RELIAFORGE_PROXMOX_TOKEN_ID=example-auditor@pve!reliaforge
RELIAFORGE_PROXMOX_TOKEN_SECRET=replace-with-pve-token-secret
RELIAFORGE_GITOPS_ARGOCD_ARGOCD_URL=https://argocd.example.com
RELIAFORGE_GITOPS_ARGOCD_API_TOKEN=replace-with-argocd-api-token
RELIAFORGE_OBSERVABILITY_PROMETHEUS_URL=http://prometheus.example.com:9090
RELIAFORGE_OBSERVABILITY_LOKI_URL=http://loki.example.com:3100
RELIAFORGE_OBSERVABILITY_ALERTMANAGER_URL=http://alertmanager.example.com:9093
RELIAFORGE_OBSERVABILITY_TEMPO_URL=http://tempo.example.com:3200
RELIAFORGE_OBSERVABILITY_HUBBLE_RELAY_URL=hubble-relay.kube-system.svc:80
```

See the [deployment guide](https://docs.reliaforge.dev/guide/infrastructure-suite.html) for full environment options and allowlist controls.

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
