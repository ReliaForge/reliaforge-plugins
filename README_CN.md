# ReliaForge 官方插件

[English](README.md)

[ReliaForge](https://reliaforge.dev/?lang=zh) 的官方基础设施插件包，同时构建并发布包含前端控制台、FastAPI 后端与全部六个官方插件的单容器镜像 `ghcr.io/reliaforge/reliaforge:latest`。

## Docker Compose 快速启动

直接使用 [`deploy/compose.yaml`](deploy/compose.yaml)：

```bash
docker compose -f deploy/compose.yaml up -d
```

或直接拉取镜像：

```bash
docker pull ghcr.io/reliaforge/reliaforge:latest
```

## 内置插件

- `infra_overview` - 首页宿主机到 K8s 节点拓扑、核心指标汇总与服务入口链接。
- `proxmox` - Proxmox VE 节点 RRD 曲线、存储池、QEMU/LXC 列表、白名单电源操作与 LXC 网页终端。
- `kubernetes` - 节点、工作负载、Pod、事件、SSE 实时日志、容器 Exec 终端与滚动重启。
- `gitops_argocd` - Argo CD 应用同步状态、线上 Git 提交哈希、资源树与手动同步。
- `observability` - Prometheus 指标查询、Loki 日志检索与 Alertmanager 告警静默。
- `ops_audit` - 本地 SQLite 操作审计表（`ops_audit.recorder`），供同进程其他插件调用记录。

## Python 包安装

装入已有 [`reliaforge-backend`](https://github.com/ReliaForge/reliaforge-backend) 的 Python 3.11+ 环境：

```bash
python -m pip install "reliaforge-plugins[all]"
```

也可按需只装指定 extras（`ops-audit`、`proxmox`、`kubernetes`、`observability`、`gitops-argocd`、`infra-overview`）。

## 配置示例

环境变量统一使用 `RELIAFORGE_<PLUGIN_ID>_` 前缀：

```env
RELIAFORGE_OPS_AUDIT_DB_PATH=/data/audit.sqlite3
RELIAFORGE_PROXMOX_API_URL=https://proxmox.example.com:8006
RELIAFORGE_PROXMOX_TOKEN_ID=example-auditor@pve!reliaforge
RELIAFORGE_PROXMOX_TOKEN_SECRET=example-token-placeholder
RELIAFORGE_GITOPS_ARGOCD_ARGOCD_URL=https://argocd.example.com
RELIAFORGE_GITOPS_ARGOCD_API_TOKEN=example-token-placeholder
```

完整环境变量与安全白名单配置见[接入基础设施套件](https://docs.reliaforge.dev/zh/guide/infrastructure-suite.html)。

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
