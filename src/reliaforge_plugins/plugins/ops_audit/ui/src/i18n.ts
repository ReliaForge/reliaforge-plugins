import type { SdkLocale } from "@reliaforge/plugin-sdk"
import type { PluginDisplayNames } from "./types"

export const auditCopy = {
  en: {
    title: "Audit",
    refresh: "Refresh",
    exportJsonl: "Export JSONL",
    exportCsv: "Export CSV",
    exportFailed: "Failed to export audit entries.",
    exportSuccessFiltered: "Exported {format} ({count} {unit}, filtered)",
    exportSuccessAll: "Exported {format} ({count} {unit})",
    entrySingular: "entry",
    entryPlural: "entries",
    dismiss: "Dismiss",
    loadingTitle: "Loading audit log",
    errorTitle: "Failed to load audit log",
    errorFallback: "Unable to query ops_audit backend.",
    memoryWarningTitle: "Non-persistent memory storage",
    memoryWarningBody: "ops_audit is running in-memory (audit_not_persistent); records reset on restart.",
    meta24hActions: "24h {count} actions",
    metaFailed: "{count} failed",
    metaTotal: "{count} total",
    metaWebhookActive: "Webhook active",
    totalEntries: "Total Entries",
    last24hTotal: "24h Actions",
    last24hSucceeded: "24h Succeeded",
    last24hAttention: "24h Failed / Blocked",
    filterPlugin: "Plugin",
    filterActor: "Actor",
    filterActorPlaceholder: "Actor...",
    filterQuery: "Search logs",
    filterQueryPlaceholder: "Search target, action, summary...",
    clearSearch: "Clear search",
    filterRisk: "Risk",
    filterStatus: "Status",
    filterTimeRange: "Time range",
    timeRangeLabels: {
      all: "All",
      "1h": "1h",
      "24h": "24h",
      "7d": "7d",
    },
    allPlugins: "All plugins",
    allRisks: "All risks",
    allStatuses: "All statuses",
    resetFilters: "Reset",
    colTime: "Occurred",
    colPlugin: "Plugin",
    colAction: "Action",
    colSummary: "Summary",
    colTarget: "Target",
    colActor: "Actor",
    colRisk: "Risk",
    colStatus: "Status",
    emptyTitle: "No audit records",
    showingRange: "{start}–{end} of {total}",
    prevPage: "Previous",
    nextPage: "Next",
    detailTitle: "Audit Entry",
    detailSummary: "Summary",
    detailSessionMetrics: "Terminal Session",
    detailDuration: "Duration",
    detailBytesIn: "Bytes In",
    detailBytesOut: "Bytes Out",
    detailMetadata: "Metadata",
    detailLoading: "Refreshing...",
    copyAuditId: "Copy Audit ID",
    copyJson: "Copy JSON",
    copied: "Copied!",
    openInPlugin: "Open in {plugin}",
    openPluginWorkspace: "Open {plugin}",
    riskLabels: {
      safe: "Safe",
      reversible: "Reversible",
      sensitive: "Sensitive",
      destructive: "Destructive",
    },
    statusLabels: {
      succeeded: "Succeeded",
      failed: "Failed",
      blocked: "Blocked",
    },
  },
  zh: {
    title: "审计",
    refresh: "刷新",
    exportJsonl: "导出 JSONL",
    exportCsv: "导出 CSV",
    exportFailed: "导出审计记录失败。",
    exportSuccessFiltered: "已导出 {format}（当前筛选条件，{count} 条记录）",
    exportSuccessAll: "已导出 {format}（共 {count} 条记录）",
    entrySingular: "条",
    entryPlural: "条",
    dismiss: "关闭",
    loadingTitle: "加载审计日志",
    errorTitle: "审计日志加载失败",
    errorFallback: "无法访问 ops_audit 后端接口。",
    memoryWarningTitle: "非持久化内存存储",
    memoryWarningBody: "ops_audit 当前以内存模式运行（audit_not_persistent），重启后记录将清空。",
    meta24hActions: "24h {count} 次操作",
    metaFailed: "{count} 失败",
    metaTotal: "共 {count} 条",
    metaWebhookActive: "Webhook 已启用",
    totalEntries: "累计记录",
    last24hTotal: "24h 操作",
    last24hSucceeded: "24h 成功",
    last24hAttention: "24h 失败/拦截",
    filterPlugin: "插件",
    filterActor: "操作者",
    filterActorPlaceholder: "操作者...",
    filterQuery: "搜索日志",
    filterQueryPlaceholder: "搜索目标、操作、摘要...",
    clearSearch: "清空搜索",
    filterRisk: "风险",
    filterStatus: "状态",
    filterTimeRange: "时间范围",
    timeRangeLabels: {
      all: "全部",
      "1h": "1h",
      "24h": "24h",
      "7d": "7d",
    },
    allPlugins: "全部插件",
    allRisks: "全部风险",
    allStatuses: "全部状态",
    resetFilters: "重置",
    colTime: "时间",
    colPlugin: "插件",
    colAction: "操作",
    colSummary: "摘要",
    colTarget: "目标对象",
    colActor: "操作者",
    colRisk: "风险",
    colStatus: "状态",
    emptyTitle: "无审计记录",
    showingRange: "第 {start}–{end} 条，共 {total} 条",
    prevPage: "上一页",
    nextPage: "下一页",
    detailTitle: "审计记录详情",
    detailSummary: "操作摘要",
    detailSessionMetrics: "终端会话指标",
    detailDuration: "持续时长",
    detailBytesIn: "输入流量",
    detailBytesOut: "输出流量",
    detailMetadata: "元数据",
    detailLoading: "正在刷新...",
    copyAuditId: "复制 ID",
    copyJson: "复制 JSON",
    copied: "已复制",
    openInPlugin: "前往 {plugin} 查看",
    openPluginWorkspace: "打开 {plugin}",
    riskLabels: {
      safe: "安全",
      reversible: "可逆",
      sensitive: "敏感",
      destructive: "破坏性",
    },
    statusLabels: {
      succeeded: "成功",
      failed: "失败",
      blocked: "已拦截",
    },
  },
} as const

export function getAuditCopy(locale: SdkLocale) {
  return auditCopy[locale]
}

export const FALLBACK_PLUGIN_IDS = [
  "platform",
  "infra_overview",
  "proxmox",
  "kubernetes",
  "docker_compose",
  "observability",
  "gitops_argocd",
  "edge_health",
  "storage_backup",
  "ops_audit",
  "dns_cache_ops",
  "endpoint_triage",
  "backup_verify",
] as const

const PLUGIN_LABELS: Record<string, { en: string; zh: string }> = {
  platform: { en: "Platform", zh: "平台" },
  infra_overview: { en: "Overview", zh: "总览" },
  proxmox: { en: "Proxmox VE", zh: "Proxmox VE" },
  kubernetes: { en: "Kubernetes", zh: "Kubernetes" },
  docker_compose: { en: "Docker Compose", zh: "Docker Compose" },
  observability: { en: "Observability", zh: "可观测性" },
  gitops_argocd: { en: "GitOps", zh: "GitOps" },
  edge_health: { en: "Edge Health", zh: "边缘健康" },
  storage_backup: { en: "Storage & Backup", zh: "存储与备份" },
  ops_audit: { en: "Audit", zh: "审计" },
  dns_cache_ops: { en: "DNS Diagnostics", zh: "DNS 诊断" },
  endpoint_triage: { en: "Endpoint Triage", zh: "端点排障" },
  backup_verify: { en: "Backup Verify", zh: "备份校验" },
}

export function localizePluginName(
  pluginId: string,
  locale: SdkLocale,
  catalog?: Record<string, PluginDisplayNames>,
): string {
  const dynamic = catalog?.[pluginId]
  const staticLabel = PLUGIN_LABELS[pluginId]
  if (locale === "zh") {
    return staticLabel?.zh ?? dynamic?.zh ?? dynamic?.en ?? pluginId
  }
  return staticLabel?.en ?? dynamic?.en ?? pluginId
}

const ACTION_LABELS: Record<string, { en: string; zh: string }> = {
  "plugin.start": { en: "Start Plugin", zh: "启动插件" },
  "plugin.stop": { en: "Stop Plugin", zh: "停止插件" },
  "plugin.restart": { en: "Restart Plugin", zh: "重启插件" },
  "lxc.terminal": { en: "LXC Terminal", zh: "LXC 终端" },
  "lxc.terminal.open": { en: "Open LXC Terminal", zh: "打开 LXC 终端" },
  "lxc.terminal.close": { en: "Close LXC Terminal", zh: "关闭 LXC 终端" },
  start: { en: "Start Guest", zh: "启动实例" },
  shutdown: { en: "Shutdown Guest", zh: "优雅关机" },
  reboot: { en: "Reboot Guest", zh: "重启实例" },
  stop: { en: "Force Stop", zh: "强制停止" },
  create_snapshot: { en: "Create Snapshot", zh: "创建快照" },
  rollback_snapshot: { en: "Rollback Snapshot", zh: "回滚快照" },
  delete_snapshot: { en: "Delete Snapshot", zh: "删除快照" },
  "pod.exec": { en: "Pod Shell", zh: "Pod 终端" },
  rollout_restart: { en: "Rollout Restart", zh: "滚动重启" },
  delete_pod: { en: "Delete Pod", zh: "删除 Pod" },
  scale: { en: "Scale Workload", zh: "调整副本数" },
  trigger_cronjob: { en: "Trigger CronJob", zh: "触发定时任务" },
  cordon: { en: "Cordon Node", zh: "隔离节点" },
  uncordon: { en: "Uncordon Node", zh: "取消隔离节点" },
  drain: { en: "Drain Node", zh: "排空节点" },
  "container.exec": { en: "Container Shell", zh: "容器终端" },
  "docker.start": { en: "Start Container", zh: "启动容器" },
  "docker.stop": { en: "Stop Container", zh: "停止容器" },
  "docker.restart": { en: "Restart Container", zh: "重启容器" },
  "docker.recreate_stack": { en: "Recreate Stack", zh: "重建编排栈" },
  "docker.pull_stack": { en: "Pull Stack Images", zh: "拉取栈镜像" },
  "docker.restart_stack": { en: "Restart Stack", zh: "重启编排栈" },
  "argocd.refresh": { en: "Refresh App", zh: "刷新应用" },
  "argocd.hard_refresh": { en: "Hard Refresh", zh: "强制刷新" },
  "argocd.sync": { en: "Sync App", zh: "同步应用" },
  "argocd.rollback": { en: "Rollback App", zh: "回滚应用" },
  "observability.create_silence": { en: "Create Silence", zh: "创建静默规则" },
  "observability.expire_silence": { en: "Expire Silence", zh: "结束静默规则" },
  "edge_health.probe_now": { en: "Probe Now", zh: "立即探测" },
  "storage.check_now": { en: "Check Now", zh: "立即检查" },
  "dns.lookup_compare": { en: "Compare DNS Resolution", zh: "DNS 解析对比" },
  "dns.multi_resolver_compare": { en: "Multi-Resolver DNS Check", zh: "多解析器 DNS 对比" },
  "dns.authoritative_latency": { en: "DNS Server Latency", zh: "DNS 服务器延迟" },
  "dns.flush_cache": { en: "Flush DNS Cache", zh: "清理 DNS 缓存" },
  "dns.reload_zones": { en: "Reload DNS Zone", zh: "重载 DNS 域名区" },
  "endpoint.http_trace": { en: "HTTP Reachability Trace", zh: "HTTP 连通性追踪" },
  "endpoint.http_probe": { en: "HTTP Endpoint Probe", zh: "HTTP 端点探测" },
  "endpoint.inspect_tls": { en: "Inspect TLS Certificate", zh: "检查 TLS 证书" },
  "endpoint.tls_inspect": { en: "Inspect TLS Certificate", zh: "检查 TLS 证书" },
  "endpoint.tcp_latency": { en: "TCP Connect Latency", zh: "TCP 建连延迟" },
  "endpoint.drain_maintenance": { en: "Pool Maintenance Drain", zh: "上游池维护摘流" },
  "backup.check_freshness": { en: "Check Backup Freshness", zh: "检查备份新鲜度" },
  "backup.verify_checksums": { en: "Verify Checksums", zh: "校验 SHA-256 摘要" },
  "backup.checksum_audit": { en: "Audit Backup Checksums", zh: "审计备份摘要" },
  "backup.prune_retention": { en: "Prune Retention", zh: "清理过期备份" },
  "backup.proxmox_sla_check": { en: "Proxmox Backup SLA", zh: "Proxmox 备份 SLA 检查" },
}

export function localizeActionLabel(actionId: string, locale: SdkLocale): string {
  const known = ACTION_LABELS[actionId]
  if (known) return known[locale]
  return actionId
}

const ZH_VERB_MAP: Record<string, string> = {
  start: "启动",
  stop: "停止",
  restart: "重启",
  refresh: "刷新",
  hard_refresh: "强制刷新",
  sync: "同步",
  rollback: "回滚",
  succeeded: "成功",
  failed: "失败",
  denied: "已拦截",
  healthy: "正常",
  expiring_soon: "即将过期",
  expired: "已过期",
  unknown: "未知",
}

function zhTerm(raw: string): string {
  return ZH_VERB_MAP[raw.toLowerCase()] ?? raw
}

const RUNBOOK_TITLE_ZH: Record<string, string> = {
  "Compare DNS Resolution": "DNS 解析对比",
  "Multi-Resolver DNS Check": "多解析器 DNS 对比",
  "Multi-Resolver DNS Compare": "多解析器 DNS 对比",
  "Authoritative DNS Latency": "权威 DNS 延迟探测",
  "DNS Authoritative Latency": "权威 DNS 延迟探测",
  "HTTP Reachability Trace": "HTTP 连通性追踪",
  "HTTP Endpoint Probe": "HTTP 端点探测",
  "Inspect TLS Certificate": "检查 TLS 证书",
  "TCP Connect Latency": "TCP 建连延迟探测",
  "TCP Latency Probe": "TCP 建连延迟探测",
  "Check Backup Freshness": "检查备份新鲜度",
  "Verify SHA-256 Checksums": "校验 SHA-256 摘要",
  "Backup Checksum Audit": "备份摘要审计",
  "SHA-256 Checksum Audit": "备份摘要审计",
  "Prune Backup Retention": "清理过期备份",
  "Proxmox Backup SLA Check": "Proxmox 备份 SLA 检查",
}

const ZH_AUDIT_SUMMARY_RULES: Array<[RegExp, (...groups: string[]) => string]> = [
  [/^Opened LXC terminal session on (.+)$/, (target) => `打开 LXC 终端 · ${target}`],
  [/^Closed LXC terminal session on (.+)$/, (target) => `关闭 LXC 终端 · ${target}`],
  [/^Opened pod exec session on (.+)$/, (target) => `打开 Pod 终端 · ${target}`],
  [/^Closed pod exec session on (.+)$/, (target) => `关闭 Pod 终端 · ${target}`],
  [/^Opened container exec session on (.+)$/, (target) => `打开容器终端 · ${target}`],
  [/^Closed container exec session on (.+)$/, (target) => `关闭容器终端 · ${target}`],
  [/^Closed session$/, () => "关闭会话"],
  [/^Starting (\S+) on (.+)$/, (action, target) => `开始执行 ${localizeActionLabel(action, "zh")} · ${target}`],
  [/^Executed (\S+) on (.+)$/, (action, target) => `已执行 ${localizeActionLabel(action, "zh")} · ${target}`],
  [/^Argo CD sync submitted asynchronously for (.+)$/, (app) => `已提交 Argo CD 同步 · ${app}`],
  [/^Argo CD rollback to revision (\S+) submitted for (.+)$/, (rev, app) => `已提交 Argo CD 回滚至版本 ${rev} · ${app}`],
  [/^Argo CD (\S+) completed for (.+)$/, (action, app) => `Argo CD ${zhTerm(action)}已完成 · ${app}`],
  [/^Argo CD (\S+) failed due to upstream error$/, (action) => `Argo CD ${zhTerm(action)}上游请求失败`],
  [/^Argo CD rejected (\S+) with HTTP (\d+)$/, (action, code) => `Argo CD 拒绝 ${zhTerm(action)}（HTTP ${code}）`],
  [/^Rollback is blocked\b.*$/i, () => "因启用了自动同步或自动自愈，已阻止回滚"],
  [/^Upstream request failed \(([^)]+)\)$/, (err) => `上游请求失败（${err}）`],
  [/^Docker (\S+) completed for (.+)$/, (action, target) => `Docker ${zhTerm(action)}已完成 · ${target}`],
  [/^Recreated stack '([^']+)' \((\d+) container\(s\) restarted\)$/, (project, count) => `已重建编排栈 ${project}（已重启 ${count} 个容器）`],
  [/^Docker Engine request failed on (.+?) \(([^)]+)\)$/, (target, err) => `Docker 引擎请求失败 · ${target}（${err}）`],
  [/^Docker Engine request failed \(([^)]+)\)$/, (err) => `Docker 引擎请求失败（${err}）`],
  [/^Docker Engine rejected (\S+) with HTTP (\d+)$/, (action, code) => `Docker 引擎拒绝 ${zhTerm(action)}（HTTP ${code}）`],
  [/^Docker returned HTTP (\d+) restarting (.+)$/, (code, target) => `重启 ${target} 时 Docker 返回 HTTP ${code}`],
  [/^Probed (\d+) endpoint\(s\), (\d+) TLS cert\(s\), (\d+) DNS check\(s\)$/, (t, c, d) => `已探测 ${t} 个端点、${c} 份 TLS 证书、${d} 项 DNS 检查`],
  [/^Run an immediate edge health probe across all configured checks$/, () => "立即执行全量边缘健康探测"],
  [/^Checked (\d+) mounts?, (\d+) pools?, (\d+) disks?, (\d+) backups? \((\d+) issues?\)$/, (m, p, dk, b, i) => `已检查 ${m} 个挂载点、${p} 个存储池、${dk} 块磁盘、${b} 项备份（${i} 个异常）`],
  [/^Checked (\d+) mounts?, (\d+) pools?, (\d+) backups? \((\d+) issues?\)$/, (m, p, b, i) => `已检查 ${m} 个挂载点、${p} 个存储池、${b} 项备份（${i} 个异常）`],
  [/^Silence created by (.+)$/, (actor) => `创建静默规则 · ${actor}`],
  [/^Silence (\S+) expired$/, (id) => `已结束静默规则 · ${id}`],
  [/^Alertmanager request failed.*$/, () => "Alertmanager 请求失败"],
  [/^Alertmanager returned HTTP (\d+)$/, (code) => `Alertmanager 返回 HTTP ${code}`],
  [/^Plugin (\S+) (\S+) (\S+) \(state=([^)]+)\)$/, (plugin, action, outcome) => `插件 ${localizePluginName(plugin, "zh")} ${zhTerm(action)}（${zhTerm(outcome)}）`],
  [/^(\S+) \((A|AAAA|CNAME)\) matched expected (\d+) IP\(s\)(?: (?:\(|in )([\d.]+\s*ms)\)?)?$/, (host, rtype, count, ms) => `${host} (${rtype}) 匹配预期 ${count} 个 IP${ms ? `（${ms}）` : ""}`],
  [/^(\S+) \((A|AAAA|CNAME)\) resolved (\d+) IP\(s\)(?: (?:\(|in )([\d.]+\s*ms)\)?)?$/, (host, rtype, count, ms) => `${host} (${rtype}) 解析到 ${count} 个 IP${ms ? `（${ms}）` : ""}`],
  [/^(\S+) \((A|AAAA|CNAME)\) mismatch: resolved=(.+)$/, (host, rtype, resolved) => `${host} (${rtype}) 解析不匹配：实际 ${resolved}`],
  [/^Multi-resolver (\S+) \(([^)]+)\)(?:: (.+))?$/i, (host, rtype, rest) => `多解析器对比 · ${host} (${rtype})${rest ? `：${rest}` : ""}`],
  [/^DNS (\S+) latency (?:to|for) (.+)$/i, (tr, rest) => `DNS ${tr.toUpperCase()} 延迟探测 · ${rest}`],
  [/^HTTP (\d+) matched expected (\d+)(?: \(([^)]+)\))?$/, (code, exp, lat) => `HTTP ${code} 符合预期 ${exp}${lat ? `（${lat}）` : ""}`],
  [/^HTTP (\d+) did not match expected (\d+)$/, (code, exp) => `HTTP ${code} 与预期 ${exp} 不符`],
  [/^HTTP (?:trace|probe) unreachable for (.+) \(([^)]+)\)$/, (url, err) => `HTTP 端点不可达 · ${url}（${err}）`],
  [/^HTTP probe failed for (.+) \(([^)]+)\)$/, (url, err) => `HTTP 探测失败 · ${url}（${err}）`],
  [/^HTTP (\d+) OK(?: \(([^)]+)\))?$/i, (code, lat) => `HTTP ${code} 正常${lat ? `（${lat}）` : ""}`],
  [/^HTTP (\d+)(?: \(([\d.]+\s*ms)\))?$/, (code, lat) => `HTTP ${code} 正常${lat ? `（${lat}）` : ""}`],
  [/^TCP (\S+) (\d+)\/(\d+) connected.*$/i, (target, ok, total) => `TCP 连通性 · ${target}（${ok}/${total} 成功）`],
  [/^TLS (\S+) status=(\S+) \(days_remaining=([^,]+), sans=(\d+)\)$/, (target, st, days, sans) => `TLS ${target} 状态：${zhTerm(st)}（剩余 ${days} 天，${sans} 个 SAN）`],
  [/^TLS (\S+) valid for (\d+) day\(s\).*$/i, (target, days) => `TLS ${target} 有效（剩余 ${days} 天）`],
  [/^Backup directory does not exist$/, () => "备份目录不存在"],
  [/^No backup files matched '(.+)'$/, (pat) => `未找到匹配「${pat}」的备份文件`],
  [/^Newest backup (.+) is fresh \(([^,]+), ([^)]+)\)$/, (file, age, size) => `最新备份 ${file} 正常（${age}，${size}）`],
  [/^Newest backup (.+) is stale \(([^>]+) > ([^)]+)\)$/, (file, age, maxAge) => `最新备份 ${file} 已过期（${age} > ${maxAge}）`],
  [/^Newest backup (.+) is (\d+B) \(< (\d+B)\)$/, (file, actual, min) => `最新备份 ${file} 体积过小（${actual} < ${min}）`],
  [/^Checksum verification: (\d+) verified, (\d+) mismatched, (\d+) missing$/, (v, m, miss) => `摘要校验：${v} 个通过，${m} 个不匹配，${miss} 个缺失`],
  [/^Dry-run retention kept (\d+) and marked (\d+) to prune$/, (k, p) => `演练保留 ${k} 个文件，标记待清理 ${p} 个`],
  [/^Retention kept (\d+) and deleted (\d+) file\(s\)$/, (k, d) => `保留 ${k} 个文件，已删除 ${d} 个`],
  [/^Runbook (\S+) completed$/, (action) => `运维剧本 ${localizeActionLabel(action, "zh")} 执行完成`],
  [/^Probe (.+)$/, (rest) => `探测 · ${rest}`],
  [/^Check (.+)$/, (rest) => `检查 · ${rest}`],
  [/^Namespace (\S+) is not in allowed_action_namespaces$/, (ns) => `命名空间 ${ns} 不在允许的操作白名单中`],
  [/^Node (\S+) is not in allowed_maintenance_nodes$/, (node) => `节点 ${node} 不在允许的维护白名单中`],
  [/^VMID (\S+) is not in allowed_action_vmids$/, (vmid) => `VMID ${vmid} 不在允许的操作白名单中`],
  [/^LXC terminal is disabled or VMID not allowed$/, () => "LXC 终端已禁用或 VMID 未授权"],
  [/^Pod exec is disabled or namespace is not allowed$/, () => "Pod 终端已禁用或命名空间未授权"],
  [/^Container exec is disabled or container is not allowed$/, () => "容器终端已禁用或容器未授权"],
  [/^Requires (admin|operator) role$/, (role) => `需要${role === "admin" ? "管理员" : "操作员"}权限`],
  [/^audit_unavailable$/, () => "审计服务不可用"],
]

function extractTrailingDuration(summary: string): { core: string; zhSuffix: string } {
  const execWithBytes = /^(.*?)\s*\(duration\s+(\d+(?:\.\d+)?)s,\s*(\d+)B\s+in,\s*(\d+)B\s+out\)$/i.exec(summary)
  if (execWithBytes) {
    return {
      core: execWithBytes[1].trim(),
      zhSuffix: `（耗时 ${execWithBytes[2]} 秒，输入 ${execWithBytes[3]}B，输出 ${execWithBytes[4]}B）`,
    }
  }
  const durationMatch = /^(.*?)\s*\(duration\s+(\d+(?:\.\d+)?)s\)$/i.exec(summary)
  if (durationMatch) {
    return {
      core: durationMatch[1].trim(),
      zhSuffix: `（耗时 ${durationMatch[2]} 秒）`,
    }
  }
  const shortDurationMatch = /^(.*?)\s*\((\d+(?:\.\d+)?)s\)$/.exec(summary)
  if (shortDurationMatch) {
    return {
      core: shortDurationMatch[1].trim(),
      zhSuffix: `（耗时 ${shortDurationMatch[2]} 秒）`,
    }
  }
  return { core: summary.trim(), zhSuffix: "" }
}

export function formatAuditSummary(summary: string, locale: SdkLocale): string {
  if (locale !== "zh" || !summary) return summary
  const { core, zhSuffix } = extractTrailingDuration(summary)

  for (const [pattern, formatter] of ZH_AUDIT_SUMMARY_RULES) {
    const match = pattern.exec(core)
    if (match) {
      return `${formatter(...match.slice(1))}${zhSuffix}`
    }
  }

  const completedMatch = /^(.+) completed$/.exec(core)
  if (completedMatch) {
    const zhTitle = RUNBOOK_TITLE_ZH[completedMatch[1].trim()]
    if (zhTitle) {
      return `${zhTitle}已完成${zhSuffix}`
    }
  }

  if (zhSuffix) {
    return `${core}${zhSuffix}`
  }
  return summary
}
