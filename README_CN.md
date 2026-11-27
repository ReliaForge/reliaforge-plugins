# ReliaForge 官方插件套件

[English](README.md)

本仓库提供 [ReliaForge](https://reliaforge.dev/zh/) 的官方基础设施、可观测性、GitOps、操作审计与控制台外观插件。

所有插件通过同一个 Python 分发包发布，并声明 `reliaforge.plugins` 入口点（`official = "reliaforge_plugins.plugins"`）。每个插件独立维护自身的 `manifest.json`、配置模型、后端路由，以及位于 `ui/dist/` 的预编译 Vite ESM 前端包。

## 内置插件

- `ops_audit`：基于单连接串行化 SQLite 的只追加操作审计记录器与时间线视图（`ops_audit.recorder`）。
- `proxmox`：Proxmox VE 资产与指标只读视图、任务日志、LXC 终端代理及受控写操作。
- `kubernetes`：Kubernetes 工作负载清点、脱敏资源预览、Pod SSE 实时日志、Exec 终端及受控写操作。
- `observability`：Prometheus 安全预设指标查询、Loki 参数化日志检索及 Alertmanager 告警与静默管理。
- `gitops_argocd`：Argo CD 应用状态查看、刷新与受控同步操作。
- `infra_overview`：跨插件聚合基础设施拓扑、服务目录导航及控制台总览挂件。
- `homoshell_theme`：可选的复古终端风控制台主题（`homoshell-pc98`），后端零副作用。

## 安装

在已安装 [`reliaforge-backend`](https://github.com/SajoLuo/reliaforge-backend) 的 Python 3.11+ 环境中安装：

```bash
python -m pip install "reliaforge-plugins[all]"
```

也可以按需安装单个插件 extras（`ops-audit`、`proxmox`、`kubernetes`、`observability`、`gitops-argocd`、`infra-overview`、`homoshell-theme`）。

## 配置示例

所有插件配置均使用 ReliaForge 管理的 `RELIAFORGE_<PLUGIN_ID>_` 环境变量前缀：

```env
RELIAFORGE_OPS_AUDIT_DB_PATH=/var/lib/reliaforge/audit.sqlite3
RELIAFORGE_PROXMOX_API_URL=https://proxmox.example.com:8006/api2/json
RELIAFORGE_PROXMOX_TOKEN_ID=example-auditor@pve!reliaforge
RELIAFORGE_PROXMOX_TOKEN_SECRET=example-token-placeholder
RELIAFORGE_GITOPS_ARGOCD_ARGOCD_URL=https://argocd.example.com
RELIAFORGE_GITOPS_ARGOCD_API_TOKEN=example-token-placeholder
```

## 开发与验证

Python 共享库与插件测试使用 `uv`：

```bash
python -m uv venv
source .venv/bin/activate  # Windows PowerShell 请使用 .venv\Scripts\Activate.ps1
python -m uv pip install -e "../reliaforge-backend" -e ".[dev]"
python -m uv run --no-sync ruff check .
python -m uv run --no-sync mypy
python -m uv run --no-sync pytest
python -m uv run --no-sync python scripts/check_open_source_hygiene.py .
```

前端插件包使用 npm workspaces（`src/reliaforge_plugins/plugins/*/ui`）。在并行开发阶段，`package.json` 通过 `file:../.worktrees/fe-core/packages/plugin-sdk` 引用 `@reliaforge/plugin-sdk`；待 `fe-core` 合并后可切换为 `file:../reliaforge-frontend/packages/plugin-sdk` 或已发布包版本。

本项目采用 [MIT License](LICENSE)。
