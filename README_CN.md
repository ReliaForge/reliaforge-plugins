# ReliaForge 官方插件

[English](README.md)

[ReliaForge](https://reliaforge.dev/?lang=zh) 的官方基础设施、可观测性、GitOps 与审计插件包（通过 `reliaforge.plugins` 入口点打包分发），并构建发布包含前端控制台、FastAPI 后端与全部九个官方插件的单容器镜像 `ghcr.io/reliaforge/reliaforge:latest`。

## Docker Compose 快速启动

使用 [`deploy/compose.yaml`](deploy/compose.yaml) 启动容器：

```bash
docker compose -f deploy/compose.yaml up -d
```

或直接拉取镜像：

```bash
docker pull ghcr.io/reliaforge/reliaforge:latest
```

要让每次部署都使用同一份镜像，请固定[发布说明](https://github.com/ReliaForge/reliaforge-plugins/releases)中的镜像摘要。从 v0.2.1 起，`X.Y.Z`、`vX.Y.Z` 和 `sha-<short-commit>` 三个标签应指向同一摘要。可执行 `docker buildx imagetools inspect ghcr.io/reliaforge/reliaforge:0.2.1` 核对。若摘要不符，请暂停部署并检查发布工作流。`latest` 跟随最新稳定版。

容器在 `8000` 端口提供控制台页面、FastAPI 后端与全部九个官方插件。对外暴露前，请设置不少于 32 位字符的 `RELIAFORGE_PROXY_SHARED_SECRET`，并在 `RELIAFORGE_PROXY_TRUSTED_NETWORKS` 中填写反代所在网段。

## 内置插件

- `infra_overview` - 8 源状态总览（`proxmox`、`kubernetes`、`observability`、`gitops_argocd`、`ops_audit`、`docker_compose`、`edge_health`、`storage_backup`）、跨层宿主机到节点拓扑与服务入口链接。
- `proxmox` - Proxmox VE 节点 RRD 曲线、存储池、QEMU/LXC 列表、快照管理、vzdump/PBS 备份状态、磁盘 SMART 健康度、QEMU Guest Agent 信息、白名单电源操作与 LXC 网页终端。
- `kubernetes` - 多集群切换、节点维护（`cordon`、`uncordon`、`drain`）、工作负载、Pod、Pod 崩溃诊断、单 Pod 与多 Pod 聚合 SSE 日志、Pod Exec 终端及滚动重启。
- `docker_compose` - Compose 栈清单、Compose 声明与运行容器配置对比、容器详情、SSE 实时日志、白名单生命周期操作与容器 Exec 终端。
- `gitops_argocd` - Argo CD 应用同步状态、线上与期望清单 Diff、发布历史、资源树及受控同步与回滚。
- `observability` - Prometheus 指标汇总、只读 PromQL 查询、采集目标与规则状态；Loki 日志检索（自动探测流标签 `level` 或 Loki 3.x `detected_level`）与日志量分布图；Tempo 链路瀑布图；Cilium Hubble eBPF 服务链路拓扑（`GET /flows/map`，未配置时自动降级为 Kubernetes + Tempo 拓扑）；Alertmanager 告警静默及跨层告警关联。
- `edge_health` - HTTP/TCP 端点探测、TLS 证书到期检查与 DNS 记录校验。
- `storage_backup` - 挂载点完整性与静默卸载检查、存储池容量、备份时效 SLA 检查，以及在启用 `proxmox` 插件时自动聚合 Proxmox VE 存储池、物理磁盘 SMART 健康度与 `vzdump` 备份 SLA。
- `ops_audit` - 追加写入的本地 SQLite 操作审计表（`ops_audit.recorder`），支持条件检索、JSONL/CSV 导出及出站 Webhook 通知（`json`、`slack`、`feishu`、`discord`、`telegram`）。

## Schema Runbook 示例

[`examples/runbooks/`](examples/runbooks/README.md) 提供三个无需前端构建步骤的 `ui_mode: "schema"` Runbook 插件，内置类型化 Pydantic 表单、RBAC 最低角色限制、单次确认令牌与 SSE 实时日志流：

- `dns_cache_ops` - 系统 DNS 解析对比（`dns.lookup_compare`）、多解析器传播比对（`dns.multi_resolver_compare`）与权威 UDP/TCP DNS 延迟探测（`dns.authoritative_latency`）。
- `endpoint_triage` - HTTP 重定向链与安全响应头探测（`endpoint.http_probe`）、TLS 握手与证书检查（`endpoint.tls_inspect`）及 TCP 建连延迟探测（`endpoint.tcp_latency`）。
- `backup_verify` - 备份新鲜度检查（`backup.check_freshness`）、`SHA256SUMS` 清单校验（`backup.verify_checksums`）、SHA-256 摘要审计（`backup.checksum_audit`）与 Proxmox `vzdump` SLA 检查（`backup.proxmox_sla_check`）。

通过 `RELIAFORGE_PLUGIN_PATHS` 与官方插件一并加载：

```bash
export RELIAFORGE_PLUGIN_PATHS=./examples/runbooks
reliaforge
```

## Python 包安装

装入已有 [`reliaforge-backend`](https://github.com/ReliaForge/reliaforge-backend) 的 Python 3.11+ 环境：

```bash
python -m pip install "reliaforge-plugins[all]"
```

也可按需安装指定 extras：`ops-audit`、`proxmox`、`kubernetes`、`docker-compose`、`observability`、`gitops-argocd`、`edge-health`、`storage-backup`、`infra-overview`。

## 配置示例

平台级配置使用 `RELIAFORGE_` 前缀，插件级配置统一使用 `RELIAFORGE_<PLUGIN_ID>_` 前缀：

```env
# 三级代理 RBAC（viewer / operator / admin）
RELIAFORGE_PROXY_GROUPS_HEADER=X-ReliaForge-Groups
RELIAFORGE_RBAC_OPERATOR_GROUPS=["sre-operators"]
RELIAFORGE_RBAC_ADMIN_GROUPS=["sre-admins"]

# Ops Audit SQLite 存储与出站 Webhook
RELIAFORGE_OPS_AUDIT_DB_PATH=/data/audit.sqlite3
RELIAFORGE_OPS_AUDIT_WEBHOOK_URL=https://hooks.example.com/services/replace-with-webhook-path
RELIAFORGE_OPS_AUDIT_WEBHOOK_FORMAT=json

# Docker Compose、Edge Health 与 Storage & Backup
RELIAFORGE_DOCKER_COMPOSE_API_URL=unix:///var/run/docker.sock
RELIAFORGE_EDGE_HEALTH_TARGETS_JSON=[{"id":"api","name":"Public API","kind":"http","url":"https://api.example.com/healthz","expected_status":200}]
RELIAFORGE_STORAGE_BACKUP_MOUNTPOINTS_JSON=[{"id":"nas","name":"Backup NAS","path":"/mnt/backups","kind":"nfs","warn_percent":80,"critical_percent":90}]

# Proxmox VE、Argo CD 与可观测性（Prometheus / Loki / Alertmanager / Tempo / Hubble eBPF）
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

完整环境变量与白名单安全策略见[接入基础设施套件](https://docs.reliaforge.dev/zh/guide/infrastructure-suite.html)。

## 本地开发与检查

```bash
python -m uv venv
source .venv/bin/activate  # PowerShell: .venv\Scripts\Activate.ps1
python -m uv pip install -e "../reliaforge-backend" -e ".[dev]"
python -m uv run --no-sync ruff check .
python -m uv run --no-sync mypy
python -m uv run --no-sync pytest
python -m uv run --no-sync python scripts/check_open_source_hygiene.py .
```

前端工作区位于 `src/reliaforge_plugins/plugins/*/ui`，执行 `npm run build` 编译。

MIT License，详见 [LICENSE](LICENSE)。
