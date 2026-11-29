import {
  Badge,
  Button,
  PageHeader,
  PluginLink,
  RelativeTime,
  StatePanel,
  StatGrid,
  StatTile,
  Status,
  apiFetch,
  useLocale,
  type PluginPageProps,
  type PluginWidgetProps,
  type SdkLocale,
} from "@reliaforge/plugin-sdk"
import {
  AlertTriangle,
  ArrowRight,
  Boxes,
  ChevronDown,
  CornerDownRight,
  ExternalLink,
  RefreshCw,
  Search,
  Server,
} from "lucide-react"
import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from "react"
import { useNavigate } from "react-router-dom"
import { DomainSummaryCards } from "./DomainSummaryCards"
import { getInfraCopy, type InfraCopy } from "./i18n"
import type {
  ArgocdSnapshot,
  AttentionItem,
  CatalogItem,
  DeepLink,
  InfraSnapshotResponse,
  KubernetesSnapshot,
  ProviderSummary,
  RecentAuditItem,
  TopologyGuest,
  TopologyHost,
} from "./types"

function pctToneClass(ratio: number): string {
  if (ratio >= 0.9) return "bg-danger"
  if (ratio >= 0.8) return "bg-warning"
  return "bg-accent"
}

function formatRatioPct(ratio: number | null | undefined): string {
  if (ratio === null || ratio === undefined || !Number.isFinite(ratio)) return "—"
  return `${(ratio * 100).toFixed(0)}%`
}

function formatProviderMetrics(provider: ProviderSummary, locale: SdkLocale, copy: InfraCopy): string {
  if (provider.status === "unavailable") return copy.unavailable
  const m = provider.metrics
  if (!m) return provider.summary

  if (provider.id === "proxmox" && "nodes" in m && "guests" in m) {
    const nWord = m.nodes === 1 ? copy.nodeWord : copy.nodesWord
    const gWord = m.guests === 1 ? copy.guestWord : copy.guestsWord
    return `${m.nodes} ${nWord} · ${m.guests} ${gWord}`
  }
  if (provider.id === "kubernetes" && "nodes_total" in m && "pods_total" in m) {
    return `${m.nodes_ready}/${m.nodes_total} ${copy.nodesWord} · ${m.pods_running}/${m.pods_total} ${copy.podsWord}`
  }
  if (provider.id === "observability" && "firing" in m) {
    return locale === "zh"
      ? `${m.firing} 触发中 · ${m.silenced ?? 0} ${copy.silencedWord}`
      : `${m.firing} firing · ${m.silenced ?? 0} ${copy.silencedWord}`
  }
  if (provider.id === "gitops_argocd" && "total" in m) {
    return locale === "zh"
      ? `${m.synced}/${m.total} 已同步 · ${m.healthy}/${m.total} ${copy.healthyWord}`
      : `${m.synced}/${m.total} synced · ${m.healthy}/${m.total} ${copy.healthyWord}`
  }
  if (provider.id === "ops_audit" && "entries_24h" in m) {
    return locale === "zh"
      ? `24h ${m.entries_24h} 条操作 · ${m.failed_24h ?? 0} 失败`
      : `${m.entries_24h} in 24h · ${m.failed_24h ?? 0} failed`
  }
  if (provider.id === "docker_compose" && "containers_total" in m) {
    return locale === "zh"
      ? `${m.containers_running ?? 0}/${m.containers_total} ${copy.runningWord} · ${m.stacks_healthy ?? 0}/${m.stacks_total ?? 0} ${copy.stacksLabel}`
      : `${m.containers_running ?? 0}/${m.containers_total} ${copy.runningWord} · ${m.stacks_healthy ?? 0}/${m.stacks_total ?? 0} stacks`
  }
  if (provider.id === "edge_health" && "targets_total" in m) {
    const minCert = "min_cert_days_remaining" in m
      ? ` · ${m.min_cert_days_remaining}${copy.daysUnit} TLS`
      : ""
    return locale === "zh"
      ? `${m.targets_healthy ?? 0}/${m.targets_total} 正常${minCert}`
      : `${m.targets_healthy ?? 0}/${m.targets_total} healthy${minCert}`
  }
  if (provider.id === "storage_backup" && "mounts_total" in m) {
    return locale === "zh"
      ? `${m.mounts_healthy ?? 0}/${m.mounts_total} ${copy.mountsLabel} · ${m.backups_fresh ?? 0}/${m.backups_total ?? 0} ${copy.freshWord}`
      : `${m.mounts_healthy ?? 0}/${m.mounts_total} mounts · ${m.backups_fresh ?? 0}/${m.backups_total ?? 0} fresh`
  }
  return provider.summary
}

const ATTENTION_KIND_LABELS: Record<string, keyof InfraCopy> = {
  alert: "attnKindAlert",
  pod_restarts: "attnKindPodRestarts",
  pod_unhealthy: "attnKindPodUnhealthy",
  argocd_app: "attnKindArgoApp",
  node_memory: "attnKindNodeMem",
  storage_pool: "attnKindStoragePool",
  container_unhealthy: "attnKindContainerUnhealthy",
  container_exited: "attnKindContainerExited",
  stack_degraded: "attnKindStackDegraded",
  http: "attnKindHttp",
  tcp: "attnKindTcp",
  tls: "attnKindTls",
  dns: "attnKindDns",
  mount: "attnKindMount",
  pool: "attnKindPool",
  backup: "attnKindBackup",
}

function attentionKindLabel(kind: string, copy: InfraCopy): string {
  const key = ATTENTION_KIND_LABELS[kind]
  if (!key) return kind
  const value = copy[key]
  return typeof value === "string" ? value : kind
}

function resolvePluginTarget(route: string, source: string): { pluginId: string; to: string } {
  const match = /^\/p\/([^/?#]+)(?:\/([^?#]*))?([?#].*)?$/.exec(route.trim())
  if (match) {
    const subPath = match[2] ?? ""
    const suffix = match[3] ?? ""
    return { pluginId: match[1], to: `${subPath}${suffix}` }
  }
  return { pluginId: source, to: "" }
}

function buildRouteWithPathFor(route: string, pathFor: (path: string) => string): string {
  const qIdx = route.search(/[?#]/)
  if (qIdx === -1) return pathFor(route)
  return `${pathFor(route.slice(0, qIdx))}${route.slice(qIdx)}`
}

const ZH_ATTENTION_DETAILS: Record<string, string> = {
  failed: "失败",
  unknown: "未知",
  "synced / degraded": "已同步 · 降级",
  "outofsync / healthy": "未同步 · 健康",
  "outofsync / degraded": "未同步 · 降级",
  "synced / missing": "已同步 · 缺失",
  "outofsync / missing": "未同步 · 缺失",
  "synced / progressing": "已同步 · 发布中",
  "outofsync / progressing": "未同步 · 发布中",
  "job failed to complete.": "任务执行失败",
  "job failed to complete": "任务执行失败",
}

function formatAttentionDetail(item: AttentionItem, locale: SdkLocale): string {
  const cleaned = item.detail.replace(/\s*\(Running\)\s*/gi, "").trim()
  if (item.kind === "pod_restarts" && typeof item.count === "number") {
    const base = locale === "zh" ? `${item.count} 次重启` : `${item.count} restarts`
    if (!cleaned || /^\d+\s*restarts?$/i.test(cleaned)) return base
    const phaseMatch = /\(([^)]+)\)/.exec(cleaned)
    return phaseMatch ? `${base} (${phaseMatch[1]})` : `${base} · ${cleaned}`
  }
  if (locale !== "zh") return cleaned
  const mapped = ZH_ATTENTION_DETAILS[cleaned.toLowerCase()]
  if (mapped) return mapped
  if (item.kind === "node_memory" || /^.+\s+memory$/i.test(cleaned)) {
    return cleaned.replace(/^(.+?)\s*memory$/i, "内存 $1")
  }
  if (item.kind === "storage_pool" || /^.+\s+used$/i.test(cleaned)) {
    return cleaned.replace(/^(.+?)\s*used$/i, "已用 $1")
  }
  if (/^\d+\s+restarts?$/i.test(cleaned)) {
    return cleaned.replace(/^(\d+)\s+restarts?$/i, "$1 次重启")
  }
  return cleaned
}

function formatCatalogSummary(item: CatalogItem, locale: SdkLocale, copy: InfraCopy): string {
  if (item.summary === "Workload unavailable") return copy.unavailable
  if (locale !== "zh") return item.summary
  return item.summary
    .replace(/\bReady\b/g, "就绪")
    .replace(/·\s*running\b/gi, "· 运行中")
    .replace(/·\s*stopped\b/gi, "· 已停止")
    .replace(/·\s*paused\b/gi, "· 已暂停")
}

function localizeCatalogCategory(category: string, copy: InfraCopy): string {
  return copy.catalogCategories[category.trim().toLowerCase()] ?? category
}

function localizeLinkLabel(label: string, copy: InfraCopy): string {
  return copy.linkLabels[label.trim().toLowerCase()] ?? label
}

function resolveCatalogRoute(item: CatalogItem): string | null {
  if (item.workload_ref) {
    const parts = item.workload_ref
      .split("/")
      .map((part) => part.trim())
      .filter(Boolean)
    if (parts.length >= 3) {
      const ns = parts[1]
      const name = parts.slice(2).join("/")
      return `/p/kubernetes?ns=${encodeURIComponent(ns)}&q=${encodeURIComponent(name)}`
    }
    return `/p/kubernetes?q=${encodeURIComponent(item.name)}`
  }
  if (item.proxmox_vmid !== null && item.proxmox_vmid !== undefined) {
    return `/p/proxmox?vmid=${item.proxmox_vmid}`
  }
  return null
}

function buildK8sTileProps(
  k8sSnap: KubernetesSnapshot | null,
  available: boolean,
  copy: InfraCopy,
): { value: string; tone: "default" | "warning" | "danger"; detail?: string } {
  if (!available || !k8sSnap) {
    return { value: copy.unavailable, tone: "default", detail: undefined }
  }
  const succeeded = k8sSnap.pods_succeeded ?? 0
  const failed = k8sSnap.pods_failed ?? 0
  const unhealthy = k8sSnap.pods_unhealthy ?? 0
  const value = succeeded > 0
    ? `${k8sSnap.pods_running} ${copy.runningWord}`
    : `${k8sSnap.pods_running} / ${k8sSnap.pods_total}`
  const tone: "default" | "warning" | "danger" = failed > 0
    ? "danger"
    : unhealthy > 0
      ? "warning"
      : "default"
  const nodesPart = `${k8sSnap.nodes_ready}/${k8sSnap.nodes_total} ${copy.nodesWord}`
  let extraPart: string
  if (failed > 0 && unhealthy > failed) {
    extraPart = `${failed} ${copy.failedWord} · ${unhealthy} ${copy.unhealthyWord}`
  } else if (failed > 0) {
    extraPart = `${failed} ${copy.failedWord}`
  } else if (unhealthy > 0) {
    extraPart = `${unhealthy} ${copy.unhealthyWord}`
  } else if (succeeded > 0) {
    extraPart = `${succeeded} ${copy.succeededWord}`
  } else {
    extraPart = `${k8sSnap.warning_events} ${copy.warningsWord}`
  }
  return {
    value,
    tone,
    detail: `${nodesPart} · ${extraPart}`,
  }
}

function buildArgoTileProps(
  argocd: ArgocdSnapshot | null,
  available: boolean,
  copy: InfraCopy,
): { value: string; tone: "default" | "warning" | "danger"; detail?: string } {
  if (!available || !argocd) {
    return { value: copy.unavailable, tone: "default", detail: undefined }
  }
  const outOfSync = argocd.out_of_sync ?? Math.max(argocd.total - argocd.synced, 0)
  const degraded = argocd.degraded ?? Math.max(argocd.total - argocd.healthy, 0)
  const tone: "default" | "warning" | "danger" = outOfSync > 0 && degraded > 0
    ? "danger"
    : outOfSync > 0 || degraded > 0
      ? "warning"
      : "default"
  const baseDetail = `${argocd.healthy}/${argocd.total} ${copy.healthyWord}`
  const suffix = degraded > 0
    ? ` · ${degraded} ${copy.degradedWord}`
    : outOfSync > 0
      ? ` · ${outOfSync} ${copy.outOfSyncWord}`
      : ""
  return {
    value: `${argocd.synced} / ${argocd.total}`,
    tone,
    detail: `${baseDetail}${suffix}`,
  }
}

function isUnconfiguredOptionalDomain(
  provider: ProviderSummary,
  snapshot: InfraSnapshotResponse,
): boolean {
  if (provider.status !== "unavailable") return false
  if (provider.id === "docker_compose") return snapshot.docker?.configured !== true
  if (provider.id === "edge_health") return snapshot.edge_health?.configured !== true
  if (provider.id === "storage_backup") return snapshot.storage_backup?.configured !== true
  return false
}

function activateOnEnterOrSpace(event: KeyboardEvent<HTMLElement>, action?: () => void) {
  if (!action) return
  if (event.key !== "Enter" && event.key !== " ") return
  event.preventDefault()
  action()
}

function QuickLinksMenu({ links, label }: { links: DeepLink[]; label: string }) {
  const [open, setOpen] = useState(false)
  const containerRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    const onPointerDown = (event: PointerEvent) => {
      if (!containerRef.current?.contains(event.target as Node | null)) {
        setOpen(false)
      }
    }
    const onKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false)
    }
    window.addEventListener("pointerdown", onPointerDown)
    window.addEventListener("keydown", onKeyDown)
    return () => {
      window.removeEventListener("pointerdown", onPointerDown)
      window.removeEventListener("keydown", onKeyDown)
    }
  }, [open])

  if (links.length === 0) return null

  return (
    <div ref={containerRef} className="relative" data-testid="infra-quick-links">
      <Button
        type="button"
        variant="secondary"
        size="small"
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setOpen((prev) => !prev)}
        className="h-8 gap-1 px-2.5 text-xs"
      >
        <span>{label}</span>
        <ChevronDown className="h-3.5 w-3.5 text-muted" aria-hidden="true" />
      </Button>
      {open ? (
        <div
          role="menu"
          className="absolute right-0 z-30 mt-1 min-w-[11rem] rounded-md border border-line bg-panel p-1 shadow-lift"
        >
          {links.map((link) => (
            <a
              key={link.href}
              href={link.href}
              target="_blank"
              rel="noreferrer"
              role="menuitem"
              onClick={() => setOpen(false)}
              className="flex w-full items-center justify-between gap-2 rounded px-2.5 py-1.5 text-xs font-medium text-ink transition-colors hover:bg-neutral-soft"
            >
              <span className="truncate">{link.label}</span>
              <ExternalLink className="h-3.5 w-3.5 shrink-0 text-muted" aria-hidden="true" />
            </a>
          ))}
        </div>
      ) : null}
    </div>
  )
}

function MiniBar({
  label,
  ratio,
  metricKey,
}: {
  label: string
  ratio: number | null | undefined
  metricKey?: "cpu" | "mem"
}) {
  const pct = ratio !== null && ratio !== undefined && Number.isFinite(ratio)
    ? Math.max(0, Math.min(100, ratio * 100))
    : null
  return (
    <span className="inline-flex items-center justify-end gap-1 text-[11px] tabular-nums text-muted xl:gap-1.5">
      <span className="shrink-0">{label}</span>
      <span
        className="h-1.5 w-6 shrink-0 overflow-hidden rounded-full bg-neutral-soft xl:w-12"
        data-topology-bar={metricKey}
      >
        <span
          className={`block h-full rounded-full ${pct !== null ? pctToneClass(ratio ?? 0) : "bg-muted/30"}`}
          style={{ width: `${pct ?? 0}%` }}
        />
      </span>
      <span className="w-8 shrink-0 text-right font-mono tabular-nums text-ink xl:w-9">{formatRatioPct(ratio)}</span>
    </span>
  )
}

function ratioBadgeToneClass(
  cpuRatio: number | null | undefined,
  memRatio: number | null | undefined,
): string {
  const cpu = cpuRatio ?? 0
  const mem = memRatio ?? 0
  if (cpu >= 0.9 || mem >= 0.9) {
    return "border-danger/30 bg-danger-soft text-danger-ink"
  }
  if (cpu >= 0.8 || mem >= 0.8) {
    return "border-warning/30 bg-warning-soft text-warning-ink"
  }
  return "border-line bg-panel-inset text-muted"
}

function MobileRatioBadge({
  cpuRatio,
  memRatio,
  copy,
}: {
  cpuRatio: number | null | undefined
  memRatio: number | null | undefined
  copy: InfraCopy
}) {
  const hasCpu = cpuRatio !== null && cpuRatio !== undefined && Number.isFinite(cpuRatio)
  const hasMem = memRatio !== null && memRatio !== undefined && Number.isFinite(memRatio)
  if (!hasCpu && !hasMem) return null

  return (
    <span
      data-topology-mobile-metrics=""
      className={`mt-0.5 inline-flex items-center rounded border px-1.5 py-0.5 font-mono text-[10px] tabular-nums sm:hidden ${ratioBadgeToneClass(cpuRatio, memRatio)}`}
    >
      {copy.hostCpu} {formatRatioPct(cpuRatio)} · {copy.hostMem} {formatRatioPct(memRatio)}
    </span>
  )
}

function TopologyMetricsColumns({
  cpuRatio,
  memRatio,
  statusNode,
  copy,
}: {
  cpuRatio: number | null | undefined
  memRatio: number | null | undefined
  statusNode: ReactNode
  copy: InfraCopy
}) {
  return (
    <div className="flex shrink-0 items-center gap-1.5 xl:gap-3.5">
      <span className="hidden w-[5.25rem] items-center justify-end sm:inline-flex xl:w-[7.25rem]">
        <MiniBar label={copy.hostCpu} ratio={cpuRatio} metricKey="cpu" />
      </span>
      <span className="hidden w-[5.5rem] items-center justify-end md:inline-flex xl:w-[7.5rem]">
        <MiniBar label={copy.hostMem} ratio={memRatio} metricKey="mem" />
      </span>
      <span
        className="inline-flex w-[3.75rem] shrink-0 items-center justify-start xl:w-[4.5rem]"
        data-topology-status=""
      >
        {statusNode}
      </span>
    </div>
  )
}

export function InfraHealthWidget(_props: PluginWidgetProps) {
  const { locale } = useLocale()
  const copy = getInfraCopy(locale)

  const [snapshot, setSnapshot] = useState<InfraSnapshotResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const payload = await apiFetch<InfraSnapshotResponse>("/plugins/infra_overview/snapshot")
      setSnapshot(payload)
    } catch (err) {
      setError(err instanceof Error ? err.message : copy.errorFallback)
    } finally {
      setLoading(false)
    }
  }, [copy.errorFallback])

  useEffect(() => {
    void load()
  }, [load])

  if (loading && !snapshot) {
    return <p className="text-xs text-muted">{copy.widgetLoading}</p>
  }

  if (error && !snapshot) {
    return (
      <div className="flex items-center justify-between gap-3 rounded-md border border-danger/25 bg-danger-soft px-3 py-2 text-xs text-danger-ink">
        <span>{error}</span>
        <Button type="button" variant="secondary" size="small" onClick={() => void load()}>
          {copy.widgetRetry}
        </Button>
      </div>
    )
  }

  if (!snapshot) return null

  const providerStatuses = new Map(snapshot.providers.map((p) => [p.id, p.status]))
  const visibleProviders = snapshot.providers.filter((p) => !isUnconfiguredOptionalDomain(p, snapshot))
  const k8sAvailable = snapshot.kubernetes !== null && providerStatuses.get("kubernetes") !== "unavailable"
  const argocdAvailable = snapshot.argocd !== null && providerStatuses.get("gitops_argocd") !== "unavailable"
  const alertsAvailable = snapshot.alerts !== null && providerStatuses.get("observability") !== "unavailable"
  const dockerSnap = snapshot.docker
  const edgeSnap = snapshot.edge_health
  const storageSnap = snapshot.storage_backup
  const attentionItems = snapshot.attention_items ?? []
  const k8sTile = buildK8sTileProps(snapshot.kubernetes, k8sAvailable, copy)
  const argoTile = buildArgoTileProps(snapshot.argocd, argocdAvailable, copy)

  return (
    <div className="space-y-4" data-testid="infra-health-widget">
      <div className="flex flex-wrap items-center gap-2">
        {visibleProviders.map((provider) => (
          <div
            key={provider.id}
            className="inline-flex items-center gap-2 rounded-md border border-line bg-panel-inset px-2.5 py-1.5 text-xs"
          >
            <span className="font-medium text-ink">{copy.providerNames[provider.id] ?? provider.id}</span>
            <Status value={provider.status} />
            <span className="tabular-nums text-muted">{formatProviderMetrics(provider, locale, copy)}</span>
          </div>
        ))}
      </div>

      <StatGrid>
        <StatTile
          label={copy.k8sTile}
          value={k8sTile.value}
          tone={k8sTile.tone}
          detail={k8sTile.detail}
        />
        <StatTile
          label={copy.argocdTile}
          value={argoTile.value}
          tone={argoTile.tone}
          detail={argoTile.detail}
        />
        <StatTile
          label={copy.alertsTile}
          value={alertsAvailable && snapshot.alerts ? snapshot.alerts.firing : copy.unavailable}
          tone={alertsAvailable && (snapshot.alerts?.firing ?? 0) > 0 ? "danger" : "default"}
          detail={
            alertsAvailable && snapshot.alerts
              ? `${snapshot.alerts.silenced} ${copy.silencedWord}`
              : undefined
          }
        />
        {dockerSnap?.configured ? (
          <StatTile
            label={copy.dockerTile}
            value={`${dockerSnap.containers_running} / ${dockerSnap.containers_total}`}
            tone={
              dockerSnap.containers_unhealthy > 0
                ? "danger"
                : dockerSnap.containers_exited > 0 || dockerSnap.stacks_healthy < dockerSnap.stacks_total
                  ? "warning"
                  : "default"
            }
            detail={`${dockerSnap.stacks_healthy}/${dockerSnap.stacks_total} ${copy.stacksLabel}`}
          />
        ) : null}
        {edgeSnap?.configured ? (
          <StatTile
            label={copy.edgeTile}
            value={`${edgeSnap.targets_healthy} / ${edgeSnap.targets_total}`}
            tone={
              edgeSnap.targets_down > 0 || edgeSnap.certs_expired > 0 || edgeSnap.dns_failing > 0
                ? "danger"
                : edgeSnap.targets_degraded > 0 || edgeSnap.certs_expiring_soon > 0
                  ? "warning"
                  : "default"
            }
            detail={
              edgeSnap.min_cert_days_remaining !== null
                ? `${copy.tlsCertsLabel}: ${edgeSnap.min_cert_days_remaining}${copy.daysUnit}`
                : undefined
            }
          />
        ) : null}
        {storageSnap?.configured ? (
          <StatTile
            label={copy.storageTile}
            value={
              storageSnap.backups_total > 0
                ? `${storageSnap.backups_fresh} / ${storageSnap.backups_total}`
                : storageSnap.mounts_total > 0
                  ? `${storageSnap.mounts_healthy} / ${storageSnap.mounts_total}`
                  : copy.noCertData
            }
            tone={
              storageSnap.mounts_unhealthy > 0 || storageSnap.pools_degraded > 0 || storageSnap.backups_failed > 0
                ? "danger"
                : storageSnap.backups_stale > 0
                  ? "warning"
                  : "default"
            }
            detail={
              storageSnap.mounts_total > 0
                ? `${storageSnap.mounts_healthy}/${storageSnap.mounts_total} ${copy.mountsLabel}`
                : undefined
            }
          />
        ) : null}
      </StatGrid>

      {attentionItems.length > 0 ? (
        <div
          data-testid="infra-widget-anomalies"
          className="space-y-1.5 rounded-md border border-line bg-panel-inset/60 p-2.5 text-xs"
        >
          <div className="flex items-center justify-between gap-2 font-medium text-ink">
            <span className="inline-flex items-center gap-1.5">
              <AlertTriangle className="h-3.5 w-3.5 text-warning-ink" aria-hidden="true" />
              <span>{copy.widgetAnomaliesHeading}</span>
            </span>
            <span className="tabular-nums text-muted">{attentionItems.length}</span>
          </div>
          <div className="space-y-1">
            {attentionItems.slice(0, 4).map((item) => {
              const target = resolvePluginTarget(item.route, item.source)
              const sourceLabel = copy.providerNames[item.source] ?? item.source
              return (
                <div key={item.id} className="flex items-center justify-between gap-2">
                  <div className="flex min-w-0 items-center gap-1.5">
                    <Status
                      value={item.severity}
                      variant="badge"
                      label={item.severity === "danger" ? copy.severityDanger : copy.severityWarning}
                    />
                    <Badge tone="neutral">{sourceLabel}</Badge>
                    <span className="truncate font-mono text-ink">{item.target}</span>
                    <span className="hidden truncate text-muted sm:inline">
                      {formatAttentionDetail(item, locale)}
                    </span>
                  </div>
                  <PluginLink
                    pluginId={target.pluginId}
                    to={target.to}
                    className="inline-flex shrink-0 items-center gap-1 font-medium text-accent hover:underline"
                  >
                    <span>{copy.openPlugin}</span>
                    <ArrowRight className="h-3 w-3" aria-hidden="true" />
                  </PluginLink>
                </div>
              )
            })}
          </div>
        </div>
      ) : null}

      <div className="flex flex-wrap items-center justify-between gap-2 pt-0.5 text-xs text-muted">
        <span className="inline-flex items-center gap-1.5">
          <span>{copy.updatedPrefix}</span>
          <RelativeTime value={snapshot.generated_at} />
        </span>
        <PluginLink
          pluginId="infra_overview"
          to=""
          className="inline-flex items-center gap-1 font-medium text-accent hover:underline"
        >
          <span>{copy.openWorkspace}</span>
          <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
        </PluginLink>
      </div>
    </div>
  )
}

function AttentionStrip({
  items,
  locale,
  copy,
  onNavigate,
}: {
  items: AttentionItem[]
  locale: SdkLocale
  copy: InfraCopy
  onNavigate: (route: string) => void
}) {
  if (items.length === 0) return null
  const hasDanger = items.some((item) => item.severity === "danger")

  return (
    <section
      aria-label={copy.attentionHeading}
      data-testid="infra-attention-strip"
      className={`overflow-hidden rounded-lg border bg-panel shadow-panel ${
        hasDanger ? "border-danger/35" : "border-warning/35"
      }`}
    >
      <div
        className={`flex items-center justify-between gap-2 border-b px-3.5 py-2 text-xs font-semibold ${
          hasDanger
            ? "border-danger/20 bg-danger-soft/50 text-danger-ink"
            : "border-warning/20 bg-warning-soft/55 text-warning-ink"
        }`}
      >
        <span className="inline-flex items-center gap-1.5">
          <AlertTriangle className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
          <span>{copy.attentionHeading}</span>
        </span>
        <span className="tabular-nums">{items.length}</span>
      </div>
      <div className="divide-y divide-line">
        {items.map((item) => {
          const target = resolvePluginTarget(item.route, item.source)
          const sourceLabel = copy.providerNames[item.source] ?? item.source
          const kindLabel = attentionKindLabel(item.kind, copy)
          const showKindBadge = kindLabel.trim().toLowerCase() !== sourceLabel.trim().toLowerCase()
          return (
            <div
              key={item.id}
              data-testid={`attention-item-${item.id}`}
              className="flex items-center justify-between gap-2 px-3.5 py-2 text-xs transition-colors hover:bg-panel-inset"
            >
              <button
                type="button"
                onClick={() => onNavigate(item.route)}
                className="flex min-w-0 flex-1 flex-wrap items-center gap-2 rounded text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent"
              >
                <span className="inline-flex max-w-full shrink-0 flex-wrap items-center gap-1.5">
                  <Status
                    value={item.severity}
                    variant="badge"
                    label={item.severity === "danger" ? copy.severityDanger : copy.severityWarning}
                    className="min-w-[4.25rem] justify-center"
                  />
                  <Badge tone="neutral" className="min-w-[5.25rem] justify-center">
                    {sourceLabel}
                  </Badge>
                  {showKindBadge ? (
                    <Badge
                      tone={item.severity === "danger" ? "danger" : "warning"}
                      className="min-w-[4.5rem] justify-center"
                    >
                      {kindLabel}
                    </Badge>
                  ) : null}
                </span>
                <span className="flex min-w-[min(100%,11rem)] flex-1 flex-wrap items-baseline gap-x-2 gap-y-0.5 sm:min-w-0 sm:flex-nowrap">
                  <span className="truncate font-mono font-semibold text-ink">{item.target}</span>
                  <span className="truncate text-muted">{formatAttentionDetail(item, locale)}</span>
                </span>
              </button>
              <PluginLink
                pluginId={target.pluginId}
                to={target.to}
                aria-label={`${copy.openPlugin} ${sourceLabel}`}
                className="inline-flex shrink-0 items-center gap-1 rounded border border-line bg-panel px-2 py-1 text-[11px] font-medium text-accent transition-colors hover:border-accent/50 hover:bg-accent-soft"
              >
                <span>{copy.openPlugin}</span>
                <ArrowRight className="h-3 w-3 shrink-0" aria-hidden="true" />
              </PluginLink>
            </div>
          )
        })}
      </div>
    </section>
  )
}

function GuestRows({
  guest,
  copy,
  onOpenProxmox,
  onOpenK8s,
}: {
  guest: TopologyGuest
  copy: InfraCopy
  onOpenProxmox: (vmid?: number) => void
  onOpenK8s: () => void
}) {
  const k8sDetail = guest.k8s_node_detail
  const k8sName = k8sDetail?.name ?? guest.k8s_node

  return (
    <div className="border-t border-line first:border-t-0">
      <button
        type="button"
        data-topology-row="guest"
        onClick={() => onOpenProxmox(guest.vmid)}
        className="flex w-full items-center justify-between gap-2 px-3.5 py-2 text-left text-xs transition-colors hover:bg-panel-inset focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent xl:gap-3"
      >
        <div className="grid min-w-0 flex-1 grid-cols-[2.25rem_3.25rem_minmax(0,1fr)] items-center gap-2.5">
          <span className="text-left font-mono tabular-nums text-muted">{guest.vmid}</span>
          <Badge tone="neutral" className="w-[3.25rem] justify-center px-0 font-mono text-[10px]">
            {guest.kind.toUpperCase()}
          </Badge>
          <div className="flex min-w-0 flex-col items-start">
            <span className="max-w-full truncate font-medium text-ink" data-topology-name="">
              {guest.name}
            </span>
            <MobileRatioBadge cpuRatio={guest.cpu_ratio} memRatio={guest.mem_ratio} copy={copy} />
          </div>
        </div>
        <TopologyMetricsColumns
          cpuRatio={guest.cpu_ratio}
          memRatio={guest.mem_ratio}
          statusNode={<Status value={guest.status} variant="dot" />}
          copy={copy}
        />
      </button>

      {k8sName ? (
        <button
          type="button"
          data-topology-row="k8s"
          onClick={(e) => {
            e.stopPropagation()
            onOpenK8s()
          }}
          className="flex w-full items-center justify-between gap-2 border-t border-line/60 bg-panel-inset/60 px-3.5 py-1.5 text-left text-xs transition-colors hover:bg-panel-inset focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent xl:gap-3"
        >
          <div className="grid min-w-0 flex-1 grid-cols-[2.25rem_3.25rem_minmax(0,1fr)] items-center gap-2.5">
            <span aria-hidden="true" />
            <span className="inline-flex items-center justify-end gap-1 pr-1 text-muted">
              <CornerDownRight className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
              <Boxes className="h-3.5 w-3.5 shrink-0 text-accent" aria-hidden="true" />
            </span>
            <span className="inline-flex min-w-0 max-w-full items-center gap-1.5">
              <span className="min-w-0 flex-1 truncate font-mono font-medium text-ink" data-topology-name="">
                {k8sName}
              </span>
              {k8sDetail ? (
                <span className="shrink-0 whitespace-nowrap text-[11px] tabular-nums text-muted">
                  · {k8sDetail.pods_running}/{k8sDetail.pods_total} {copy.podsWord}
                </span>
              ) : null}
            </span>
          </div>
          <TopologyMetricsColumns
            cpuRatio={k8sDetail?.cpu_ratio}
            memRatio={k8sDetail?.mem_ratio}
            statusNode={
              k8sDetail ? (
                <Status
                  value={k8sDetail.ready ? "online" : "error"}
                  variant="dot"
                  label={k8sDetail.ready ? copy.nodeReady : copy.nodeNotReady}
                />
              ) : (
                <Badge tone="neutral">{copy.k8sNodeTag}</Badge>
              )
            }
            copy={copy}
          />
        </button>
      ) : null}
    </div>
  )
}

function TopologyPanel({
  hosts,
  copy,
  onOpenProxmox,
  onOpenK8s,
}: {
  hosts: TopologyHost[]
  copy: InfraCopy
  onOpenProxmox: (vmid?: number) => void
  onOpenK8s: () => void
}) {
  return (
    <section
      className="overflow-hidden rounded-lg border border-line bg-panel shadow-panel"
      data-testid="infra-topology"
    >
      <div className="flex items-center justify-between border-b border-line bg-panel-inset px-3.5 py-2">
        <h2 className="text-xs font-semibold text-ink">{copy.topologyHeading}</h2>
        <span className="text-xs tabular-nums text-muted">{hosts.length}</span>
      </div>

      {hosts.length === 0 ? (
        <p className="px-4 py-8 text-center text-xs text-muted">{copy.topologyEmpty}</p>
      ) : (
        <div className="divide-y divide-line">
          {hosts.map((host) => (
            <div key={host.host}>
              <button
                type="button"
                data-topology-row="host"
                onClick={() => onOpenProxmox()}
                className="flex w-full items-center justify-between gap-2 bg-panel-inset/45 px-3.5 py-2 text-left text-xs transition-colors hover:bg-panel-inset focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent xl:gap-3"
              >
                <div className="flex min-w-0 flex-1 flex-col items-start">
                  <div className="flex w-full min-w-0 items-center gap-2">
                    <Server className="h-3.5 w-3.5 shrink-0 text-accent" aria-hidden="true" />
                    <span className="truncate font-mono font-semibold text-ink">{host.host}</span>
                    <span className="hidden shrink-0 text-[11px] tabular-nums text-muted sm:inline">
                      · {host.guests.length} {host.guests.length === 1 ? copy.guestWord : copy.guestsWord}
                    </span>
                  </div>
                  <MobileRatioBadge cpuRatio={host.cpu_ratio} memRatio={host.mem_ratio} copy={copy} />
                </div>
                <TopologyMetricsColumns
                  cpuRatio={host.cpu_ratio}
                  memRatio={host.mem_ratio}
                  statusNode={<Status value={host.status} variant="dot" />}
                  copy={copy}
                />
              </button>

              {host.guests.length > 0 ? (
                <div>
                  {host.guests.map((guest) => (
                    <GuestRows
                      key={`${guest.kind}-${guest.vmid}`}
                      guest={guest}
                      copy={copy}
                      onOpenProxmox={onOpenProxmox}
                      onOpenK8s={onOpenK8s}
                    />
                  ))}
                </div>
              ) : null}
            </div>
          ))}
        </div>
      )}
    </section>
  )
}

function CatalogPanel({
  items,
  categories,
  categoryFilter,
  searchQuery,
  locale,
  copy,
  onCategoryChange,
  onSearchChange,
  onNavigate,
}: {
  items: CatalogItem[]
  categories: string[]
  categoryFilter: string
  searchQuery: string
  locale: SdkLocale
  copy: InfraCopy
  onCategoryChange: (cat: string) => void
  onSearchChange: (q: string) => void
  onNavigate: (route: string) => void
}) {
  return (
    <section
      className="flex flex-col overflow-hidden rounded-lg border border-line bg-panel shadow-panel lg:col-span-5"
      data-testid="infra-catalog"
    >
      <div className="space-y-2 border-b border-line bg-panel-inset px-3.5 py-2">
        <div className="flex items-center justify-between gap-2">
          <h2 className="text-xs font-semibold text-ink">{copy.catalogHeading}</h2>
          <div className="flex min-w-[9rem] max-w-[13rem] flex-1 items-center gap-1.5 rounded-md border border-line bg-panel px-2 py-1">
            <Search className="h-3 w-3 shrink-0 text-muted" aria-hidden="true" />
            <input
              type="search"
              value={searchQuery}
              onChange={(e) => onSearchChange(e.target.value)}
              placeholder={copy.catalogSearch}
              aria-label={copy.catalogSearch}
              className="w-full bg-transparent text-xs text-ink placeholder:text-muted focus:outline-none"
            />
          </div>
        </div>
        {categories.length > 1 ? (
          <div className="flex flex-wrap gap-1">
            <button
              type="button"
              onClick={() => onCategoryChange("")}
              className={`rounded px-2 py-0.5 text-[11px] font-medium transition-colors ${
                categoryFilter === ""
                  ? "bg-accent-soft text-accent"
                  : "border border-line bg-panel text-muted hover:text-ink"
              }`}
            >
              {copy.catalogAllCategories}
            </button>
            {categories.map((cat) => (
              <button
                key={cat}
                type="button"
                onClick={() => onCategoryChange(cat)}
                className={`rounded px-2 py-0.5 text-[11px] font-medium transition-colors ${
                  categoryFilter === cat
                    ? "bg-accent-soft text-accent"
                    : "border border-line bg-panel text-muted hover:text-ink"
                }`}
              >
                {localizeCatalogCategory(cat, copy)}
              </button>
            ))}
          </div>
        ) : null}
      </div>

      {items.length === 0 ? (
        <p className="px-4 py-8 text-center text-xs text-muted">{copy.catalogEmpty}</p>
      ) : (
        <div className="divide-y divide-line">
          {items.map((item) => {
            const targetRoute = resolveCatalogRoute(item)
            return (
              <div
                key={item.id}
                data-catalog-row={item.id}
                role={targetRoute ? "link" : undefined}
                tabIndex={targetRoute ? 0 : undefined}
                onClick={targetRoute ? () => onNavigate(targetRoute) : undefined}
                onKeyDown={
                  targetRoute
                    ? (e) => {
                        if (e.target === e.currentTarget) {
                          activateOnEnterOrSpace(e, () => onNavigate(targetRoute))
                        }
                      }
                    : undefined
                }
                className={`flex flex-wrap items-center justify-between gap-x-2.5 gap-y-1.5 px-3.5 py-2.5 transition-colors sm:flex-nowrap sm:gap-3 ${
                  targetRoute
                    ? "cursor-pointer hover:bg-panel-inset/65 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent"
                    : "hover:bg-panel-inset/50"
                }`}
              >
                <div className="min-w-[12rem] flex-1 space-y-0.5 sm:min-w-0">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="truncate text-xs font-semibold text-ink">{item.name}</span>
                    <Badge tone="neutral">{localizeCatalogCategory(item.category, copy)}</Badge>
                    <Status value={item.status} />
                  </div>
                  <p className="truncate text-[11px] text-muted">{formatCatalogSummary(item, locale, copy)}</p>
                </div>
                {item.links.length > 0 ? (
                  <div className="flex shrink-0 flex-wrap items-center gap-1">
                    {item.links.map((link) => {
                      const text = localizeLinkLabel(link.label, copy)
                      return (
                        <a
                          key={link.href}
                          href={link.href}
                          target="_blank"
                          rel="noreferrer"
                          title={text}
                          onClick={(e) => e.stopPropagation()}
                          className="inline-flex h-6 shrink-0 items-center gap-1 whitespace-nowrap rounded border border-line bg-panel px-1.5 text-[11px] font-medium text-ink transition-colors hover:bg-neutral-soft sm:h-7 sm:px-2"
                        >
                          <span>{text}</span>
                          <ExternalLink className="h-3 w-3 shrink-0 text-muted" aria-hidden="true" />
                        </a>
                      )
                    })}
                  </div>
                ) : null}
              </div>
            )
          })}
        </div>
      )}
    </section>
  )
}

function auditRiskTone(risk: string | undefined): "success" | "warning" | "danger" | "neutral" {
  const normalized = risk?.trim().toLowerCase()
  if (normalized === "safe") return "success"
  if (normalized === "reversible" || normalized === "sensitive") return "warning"
  if (normalized === "destructive") return "danger"
  return "neutral"
}

function RecentAuditStrip({
  entries,
  copy,
  onOpenAudit,
}: {
  entries: RecentAuditItem[]
  copy: InfraCopy
  onOpenAudit: () => void
}) {
  return (
    <section
      className="overflow-hidden rounded-lg border border-line bg-panel shadow-panel"
      data-testid="infra-recent-audit"
    >
      <div className="flex items-center justify-between gap-2 border-b border-line bg-panel-inset px-3.5 py-2">
        <h2 className="text-xs font-semibold text-ink">{copy.recentAuditHeading}</h2>
        <PluginLink pluginId="ops_audit" to="" className="text-xs font-medium text-accent hover:underline">
          {copy.viewFullAudit}
        </PluginLink>
      </div>
      {entries.length === 0 ? (
        <p className="px-3.5 py-4 text-center text-xs text-muted">{copy.recentAuditEmpty}</p>
      ) : (
        <div className="divide-y divide-line">
          {entries.slice(0, 5).map((entry) => {
            const riskKey = entry.risk?.trim().toLowerCase()
            const riskLabel = riskKey ? (copy.riskLabels[riskKey] ?? entry.risk) : null
            return (
              <button
                key={entry.id}
                type="button"
                data-audit-row={entry.id}
                onClick={onOpenAudit}
                className="block w-full px-3.5 py-2 text-left text-xs transition-colors hover:bg-panel-inset focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex min-w-0 flex-wrap items-center gap-1.5">
                    <Status value={entry.status} />
                    <Badge tone="neutral">{copy.providerNames[entry.plugin_id] ?? entry.plugin_id}</Badge>
                    {riskLabel ? (
                      <Badge tone={auditRiskTone(entry.risk)}>{riskLabel}</Badge>
                    ) : null}
                    <span className="font-mono font-medium text-ink">{entry.action_id}</span>
                    <span className="truncate font-mono text-muted">{entry.target}</span>
                  </div>
                  <div className="flex shrink-0 items-center gap-2 text-muted">
                    <span>{entry.actor}</span>
                    <RelativeTime value={entry.occurred_at} />
                  </div>
                </div>
                {entry.summary ? (
                  <p className="mt-0.5 truncate text-[11px] text-muted">{entry.summary}</p>
                ) : null}
              </button>
            )
          })}
        </div>
      )}
    </section>
  )
}

function computeHostAverages(topology: TopologyHost[]) {
  if (topology.length === 0) return null
  const cpuAvg = topology.reduce((sum, h) => sum + h.cpu_ratio, 0) / topology.length
  const memAvg = topology.reduce((sum, h) => sum + h.mem_ratio, 0) / topology.length
  return { cpuAvg, memAvg }
}

export function InfraOverviewPage(_props: PluginPageProps) {
  const { locale, pathFor } = useLocale()
  const copy = getInfraCopy(locale)
  const navigate = useNavigate()

  const [snapshot, setSnapshot] = useState<InfraSnapshotResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [categoryFilter, setCategoryFilter] = useState("")
  const [searchQuery, setSearchQuery] = useState("")
  const requestIdRef = useRef(0)

  const loadSnapshot = useCallback(async () => {
    const reqId = ++requestIdRef.current
    setLoading(true)
    setError(null)
    try {
      const payload = await apiFetch<InfraSnapshotResponse>("/plugins/infra_overview/snapshot")
      if (reqId !== requestIdRef.current) return
      setSnapshot(payload)
    } catch (err) {
      if (reqId !== requestIdRef.current) return
      setError(err instanceof Error ? err.message : copy.errorFallback)
    } finally {
      if (reqId === requestIdRef.current) {
        setLoading(false)
      }
    }
  }, [copy.errorFallback])

  useEffect(() => {
    void loadSnapshot()
  }, [loadSnapshot])

  const categories = useMemo(() => {
    const items = snapshot?.catalog ?? []
    return Array.from(new Set(items.map((item) => item.category))).sort()
  }, [snapshot?.catalog])

  const filteredCatalog = useMemo(() => {
    const query = searchQuery.trim().toLowerCase()
    return (snapshot?.catalog ?? []).filter((item) => {
      if (categoryFilter && item.category !== categoryFilter) return false
      if (!query) return true
      const localizedCat = localizeCatalogCategory(item.category, copy).toLowerCase()
      return (
        item.name.toLowerCase().includes(query)
        || item.category.toLowerCase().includes(query)
        || localizedCat.includes(query)
        || item.summary.toLowerCase().includes(query)
        || (item.workload_ref?.toLowerCase().includes(query) ?? false)
      )
    })
  }, [categoryFilter, copy, searchQuery, snapshot?.catalog])

  if (loading && !snapshot) {
    return <StatePanel kind="loading" title={copy.loadingTitle} />
  }

  if (error && !snapshot) {
    return <StatePanel kind="error" title={copy.errorTitle} description={error} onRetry={loadSnapshot} />
  }

  if (!snapshot) return null

  const providerMap = new Map(snapshot.providers.map((p) => [p.id, p]))
  const pveProvider = providerMap.get("proxmox")
  const pveAvailable = pveProvider?.status !== "unavailable" && snapshot.topology.length > 0
  const k8sAvailable = snapshot.kubernetes !== null && providerMap.get("kubernetes")?.status !== "unavailable"
  const argocdAvailable = snapshot.argocd !== null && providerMap.get("gitops_argocd")?.status !== "unavailable"
  const alertsAvailable = snapshot.alerts !== null && providerMap.get("observability")?.status !== "unavailable"

  const attentionItems = snapshot.attention_items ?? []
  const hasDangerAttention = attentionItems.some((item) => item.severity === "danger")
  const hostAverages = computeHostAverages(snapshot.topology)
  const pveMetrics = pveProvider?.metrics
  const pveCpuDetail = pveMetrics
    ? `${pveMetrics.vms_running ?? 0}/${pveMetrics.vms_total ?? 0} VM · ${pveMetrics.lxcs_running ?? 0}/${pveMetrics.lxcs_total ?? 0} LXC`
    : pveProvider ? formatProviderMetrics(pveProvider, locale, copy) : undefined
  const pveMemDetail = snapshot.topology.length === 1
    ? snapshot.topology[0].host
    : snapshot.topology.map((h) => `${h.host} ${(h.mem_ratio * 100).toFixed(0)}%`).join(" · ")

  const k8sTile = buildK8sTileProps(snapshot.kubernetes, k8sAvailable, copy)
  const argoTile = buildArgoTileProps(snapshot.argocd, argocdAvailable, copy)

  const go = (route: string) => navigate(buildRouteWithPathFor(route, pathFor))

  return (
    <div className="space-y-4">
      <PageHeader
        title={copy.title}
        meta={
          <>
            {attentionItems.length === 0 ? (
              <Status value="ok" variant="dot" label={copy.allHealthy} />
            ) : (
              <Status
                value={hasDangerAttention ? "error" : "warning"}
                variant="badge"
                label={copy.attentionCount.replace("{n}", String(attentionItems.length))}
              />
            )}
            <span aria-hidden="true">·</span>
            <span className="inline-flex items-center gap-1">
              <span>{copy.updatedPrefix}</span>
              <RelativeTime value={snapshot.generated_at} />
            </span>
          </>
        }
        actions={
          <div className="flex items-center gap-1.5">
            <QuickLinksMenu links={snapshot.platform_links} label={copy.quickLinks} />
            <Button
              type="button"
              variant="secondary"
              size="small"
              disabled={loading}
              aria-label={copy.refresh}
              title={copy.refresh}
              onClick={() => void loadSnapshot()}
              className="h-8 w-8 p-0"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} aria-hidden="true" />
            </Button>
          </div>
        }
      />

      {error ? (
        <div role="alert" className="rounded-lg border border-danger/25 bg-danger-soft px-3.5 py-2.5 text-xs text-danger-ink">
          {error}
        </div>
      ) : null}

      <AttentionStrip items={attentionItems} locale={locale} copy={copy} onNavigate={go} />

      <StatGrid data-testid="infra-summary-tiles">
        <StatTile
          label={copy.pveCpuTile}
          value={pveAvailable && hostAverages ? `${(hostAverages.cpuAvg * 100).toFixed(0)}%` : copy.unavailable}
          tone={pveAvailable && hostAverages && hostAverages.cpuAvg >= 0.85 ? "warning" : "default"}
          detail={pveAvailable ? pveCpuDetail : undefined}
          role={pveAvailable ? "link" : undefined}
          tabIndex={pveAvailable ? 0 : undefined}
          onClick={pveAvailable ? () => go("/p/proxmox") : undefined}
          onKeyDown={pveAvailable ? (e) => activateOnEnterOrSpace(e, () => go("/p/proxmox")) : undefined}
          className={pveAvailable ? "cursor-pointer transition-colors hover:border-accent/50" : undefined}
        />
        <StatTile
          label={copy.pveMemTile}
          value={pveAvailable && hostAverages ? `${(hostAverages.memAvg * 100).toFixed(0)}%` : copy.unavailable}
          tone={
            pveAvailable && hostAverages
              ? hostAverages.memAvg >= 0.9
                ? "danger"
                : hostAverages.memAvg >= 0.8
                  ? "warning"
                  : "default"
              : "default"
          }
          detail={pveAvailable ? pveMemDetail : undefined}
          role={pveAvailable ? "link" : undefined}
          tabIndex={pveAvailable ? 0 : undefined}
          onClick={pveAvailable ? () => go("/p/proxmox") : undefined}
          onKeyDown={pveAvailable ? (e) => activateOnEnterOrSpace(e, () => go("/p/proxmox")) : undefined}
          className={pveAvailable ? "cursor-pointer transition-colors hover:border-accent/50" : undefined}
        />
        <StatTile
          label={copy.k8sTile}
          value={k8sTile.value}
          tone={k8sTile.tone}
          detail={k8sTile.detail}
          role={k8sAvailable ? "link" : undefined}
          tabIndex={k8sAvailable ? 0 : undefined}
          onClick={k8sAvailable ? () => go("/p/kubernetes") : undefined}
          onKeyDown={k8sAvailable ? (e) => activateOnEnterOrSpace(e, () => go("/p/kubernetes")) : undefined}
          className={k8sAvailable ? "cursor-pointer transition-colors hover:border-accent/50" : undefined}
        />
        <StatTile
          label={copy.argocdTile}
          value={argoTile.value}
          tone={argoTile.tone}
          detail={argoTile.detail}
          role={argocdAvailable ? "link" : undefined}
          tabIndex={argocdAvailable ? 0 : undefined}
          onClick={argocdAvailable ? () => go("/p/gitops_argocd") : undefined}
          onKeyDown={argocdAvailable ? (e) => activateOnEnterOrSpace(e, () => go("/p/gitops_argocd")) : undefined}
          className={argocdAvailable ? "cursor-pointer transition-colors hover:border-accent/50" : undefined}
        />
        <StatTile
          label={copy.alertsTile}
          value={alertsAvailable && snapshot.alerts ? snapshot.alerts.firing : copy.unavailable}
          tone={alertsAvailable && (snapshot.alerts?.firing ?? 0) > 0 ? "danger" : "default"}
          detail={
            alertsAvailable && snapshot.alerts
              ? `${snapshot.alerts.silenced} ${copy.silencedWord}${
                  snapshot.alerts.meta ? ` · ${snapshot.alerts.meta} ${copy.metaWord}` : ""
                }`
              : undefined
          }
          role={alertsAvailable ? "link" : undefined}
          tabIndex={alertsAvailable ? 0 : undefined}
          onClick={alertsAvailable ? () => go("/p/observability?tab=alerts") : undefined}
          onKeyDown={alertsAvailable ? (e) => activateOnEnterOrSpace(e, () => go("/p/observability?tab=alerts")) : undefined}
          className={alertsAvailable ? "cursor-pointer transition-colors hover:border-accent/50" : undefined}
        />
      </StatGrid>

      <DomainSummaryCards snapshot={snapshot} providerMap={providerMap} copy={copy} />

      <div className="grid grid-cols-1 items-start gap-4 lg:grid-cols-12">
        <div className="flex flex-col gap-4 lg:col-span-7">
          <TopologyPanel
            hosts={snapshot.topology}
            copy={copy}
            onOpenProxmox={(vmid) => go(vmid !== undefined ? `/p/proxmox?vmid=${vmid}` : "/p/proxmox")}
            onOpenK8s={() => go("/p/kubernetes?tab=nodes")}
          />
          <RecentAuditStrip
            entries={snapshot.recent_audit}
            copy={copy}
            onOpenAudit={() => go("/p/ops_audit")}
          />
        </div>
        <CatalogPanel
          items={filteredCatalog}
          categories={categories}
          categoryFilter={categoryFilter}
          searchQuery={searchQuery}
          locale={locale}
          copy={copy}
          onCategoryChange={setCategoryFilter}
          onSearchChange={setSearchQuery}
          onNavigate={go}
        />
      </div>
    </div>
  )
}
