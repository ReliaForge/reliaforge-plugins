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
import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react"
import { useNavigate } from "react-router-dom"
import { getInfraCopy, type InfraCopy } from "./i18n"
import type {
  AttentionItem,
  CatalogItem,
  DeepLink,
  InfraSnapshotResponse,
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
  return provider.summary
}

function attentionKindLabel(kind: string, copy: InfraCopy): string {
  if (kind === "alert") return copy.attnKindAlert
  if (kind === "pod_restarts") return copy.attnKindPodRestarts
  if (kind === "pod_unhealthy") return copy.attnKindPodUnhealthy
  if (kind === "argocd_app") return copy.attnKindArgoApp
  if (kind === "node_memory") return copy.attnKindNodeMem
  if (kind === "storage_pool") return copy.attnKindStoragePool
  return kind
}

function formatAttentionDetail(item: AttentionItem, locale: SdkLocale): string {
  const cleaned = item.detail.replace(/\s*\(Running\)\s*/gi, "").trim()
  if (item.kind === "pod_restarts" && typeof item.count === "number") {
    const base = locale === "zh" ? `${item.count} 次重启` : `${item.count} restarts`
    if (!cleaned || /^\d+\s*restarts$/i.test(cleaned)) return base
    const phaseMatch = /\(([^)]+)\)/.exec(cleaned)
    return phaseMatch ? `${base} (${phaseMatch[1]})` : `${base} · ${cleaned}`
  }
  if (locale !== "zh") return cleaned
  if (item.kind === "node_memory") {
    return cleaned.replace(/\s*memory$/i, " 内存")
  }
  if (item.kind === "storage_pool") {
    return cleaned.replace(/\s*used$/i, " 已用")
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

function localizeLinkLabel(label: string, locale: SdkLocale): string {
  if (locale !== "zh") return label
  const normalized = label.trim().toLowerCase()
  if (normalized === "open") return "打开"
  if (normalized === "docs") return "文档"
  if (normalized === "dashboard") return "面板"
  return label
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

function MiniBar({ label, ratio }: { label: string; ratio: number | null | undefined }) {
  const pct = ratio !== null && ratio !== undefined && Number.isFinite(ratio)
    ? Math.max(0, Math.min(100, ratio * 100))
    : null
  return (
    <span className="inline-flex items-center gap-1.5 text-[11px] tabular-nums text-muted">
      <span>{label}</span>
      <span className="h-1.5 w-12 overflow-hidden rounded-sm bg-neutral-soft">
        <span
          className={`block h-full ${pct !== null ? pctToneClass(ratio ?? 0) : "bg-muted/30"}`}
          style={{ width: `${pct ?? 0}%` }}
        />
      </span>
      <span className="w-8 text-right font-mono text-ink">{formatRatioPct(ratio)}</span>
    </span>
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
  const k8sAvailable = snapshot.kubernetes !== null && providerStatuses.get("kubernetes") !== "unavailable"
  const argocdAvailable = snapshot.argocd !== null && providerStatuses.get("gitops_argocd") !== "unavailable"
  const alertsAvailable = snapshot.alerts !== null && providerStatuses.get("observability") !== "unavailable"

  return (
    <div className="space-y-3" data-testid="infra-health-widget">
      <div className="flex flex-wrap items-center gap-2">
        {snapshot.providers.map((provider) => (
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
          value={
            k8sAvailable && snapshot.kubernetes
              ? (snapshot.kubernetes.pods_succeeded ?? 0) > 0
                ? `${snapshot.kubernetes.pods_running} ${copy.runningWord}`
                : `${snapshot.kubernetes.pods_running} / ${snapshot.kubernetes.pods_total}`
              : copy.unavailable
          }
          detail={
            k8sAvailable && snapshot.kubernetes
              ? `${snapshot.kubernetes.nodes_ready}/${snapshot.kubernetes.nodes_total} ${copy.nodesWord}${
                  (snapshot.kubernetes.pods_succeeded ?? 0) > 0
                    ? ` · ${snapshot.kubernetes.pods_succeeded} ${copy.succeededWord}`
                    : ` · ${snapshot.kubernetes.warning_events} ${copy.warningsWord}`
                }`
              : undefined
          }
        />
        <StatTile
          label={copy.argocdTile}
          value={
            argocdAvailable && snapshot.argocd
              ? `${snapshot.argocd.synced} / ${snapshot.argocd.total}`
              : copy.unavailable
          }
          detail={
            argocdAvailable && snapshot.argocd
              ? `${snapshot.argocd.healthy}/${snapshot.argocd.total} ${copy.healthyWord}`
              : undefined
          }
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
      </StatGrid>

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
        {items.map((item) => (
          <button
            key={item.id}
            type="button"
            onClick={() => onNavigate(item.route)}
            className="flex w-full items-center justify-between gap-3 px-3.5 py-2 text-left text-xs transition-colors hover:bg-panel-inset focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent"
          >
            <div className="flex min-w-0 flex-wrap items-center gap-2">
              <Status value={item.severity} variant="badge" label={attentionKindLabel(item.kind, copy)} />
              <span className="truncate font-mono font-semibold text-ink">{item.target}</span>
              <span className="truncate text-muted">{formatAttentionDetail(item, locale)}</span>
            </div>
            <ArrowRight className="h-3.5 w-3.5 shrink-0 text-muted" aria-hidden="true" />
          </button>
        ))}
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
  onOpenProxmox: () => void
  onOpenK8s: () => void
}) {
  const k8sDetail = guest.k8s_node_detail
  const k8sName = k8sDetail?.name ?? guest.k8s_node

  return (
    <div className="border-t border-line first:border-t-0">
      <button
        type="button"
        onClick={onOpenProxmox}
        className="flex w-full items-center justify-between gap-3 px-3.5 py-2 text-left text-xs transition-colors hover:bg-panel-inset focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent"
      >
        <div className="flex min-w-0 items-center gap-2">
          <span className="w-8 shrink-0 font-mono tabular-nums text-muted">{guest.vmid}</span>
          <Badge tone="neutral">{guest.kind.toUpperCase()}</Badge>
          <span className="truncate font-medium text-ink">{guest.name}</span>
        </div>
        <div className="flex shrink-0 items-center gap-3">
          {guest.cpu_ratio !== null && guest.cpu_ratio !== undefined ? (
            <span className="hidden sm:inline-flex">
              <MiniBar label={copy.hostCpu} ratio={guest.cpu_ratio} />
            </span>
          ) : null}
          {guest.mem_ratio !== null && guest.mem_ratio !== undefined ? (
            <span className="hidden md:inline-flex">
              <MiniBar label={copy.hostMem} ratio={guest.mem_ratio} />
            </span>
          ) : null}
          <Status value={guest.status} variant="dot" />
        </div>
      </button>

      {k8sName ? (
        <button
          type="button"
          onClick={onOpenK8s}
          className="flex w-full items-center justify-between gap-3 border-t border-line/60 bg-panel-inset/60 py-1.5 pl-9 pr-3.5 text-left text-xs transition-colors hover:bg-panel-inset focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent"
        >
          <div className="flex min-w-0 items-center gap-2">
            <CornerDownRight className="h-3.5 w-3.5 shrink-0 text-muted" aria-hidden="true" />
            <Boxes className="h-3.5 w-3.5 shrink-0 text-accent" aria-hidden="true" />
            <span className="truncate font-mono font-medium text-ink">{k8sName}</span>
            {k8sDetail ? (
              <span className="shrink-0 tabular-nums text-muted">
                · {k8sDetail.pods_running}/{k8sDetail.pods_total} {copy.podsWord}
              </span>
            ) : null}
          </div>
          <div className="flex shrink-0 items-center gap-3">
            {k8sDetail && k8sDetail.cpu_ratio !== null && k8sDetail.cpu_ratio !== undefined ? (
              <span className="hidden sm:inline-flex">
                <MiniBar label={copy.hostCpu} ratio={k8sDetail.cpu_ratio} />
              </span>
            ) : null}
            {k8sDetail && k8sDetail.mem_ratio !== null && k8sDetail.mem_ratio !== undefined ? (
              <span className="hidden md:inline-flex">
                <MiniBar label={copy.hostMem} ratio={k8sDetail.mem_ratio} />
              </span>
            ) : null}
            {k8sDetail ? (
              <Status
                value={k8sDetail.ready ? "online" : "error"}
                variant="dot"
                label={k8sDetail.ready ? copy.nodeReady : copy.nodeNotReady}
              />
            ) : (
              <Badge tone="neutral">{copy.k8sNodeTag}</Badge>
            )}
          </div>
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
  onOpenProxmox: () => void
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
                onClick={onOpenProxmox}
                className="flex w-full flex-wrap items-center justify-between gap-2 bg-panel-inset/45 px-3.5 py-2 text-left text-xs transition-colors hover:bg-panel-inset focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent"
              >
                <div className="flex items-center gap-2">
                  <Server className="h-3.5 w-3.5 shrink-0 text-accent" aria-hidden="true" />
                  <span className="font-mono font-semibold text-ink">{host.host}</span>
                  <Status value={host.status} variant="dot" />
                </div>
                <div className="flex flex-wrap items-center gap-3">
                  <MiniBar label={copy.hostCpu} ratio={host.cpu_ratio} />
                  <MiniBar label={copy.hostMem} ratio={host.mem_ratio} />
                </div>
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
}: {
  items: CatalogItem[]
  categories: string[]
  categoryFilter: string
  searchQuery: string
  locale: SdkLocale
  copy: InfraCopy
  onCategoryChange: (cat: string) => void
  onSearchChange: (q: string) => void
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
                {cat}
              </button>
            ))}
          </div>
        ) : null}
      </div>

      {items.length === 0 ? (
        <p className="px-4 py-8 text-center text-xs text-muted">{copy.catalogEmpty}</p>
      ) : (
        <div className="divide-y divide-line">
          {items.map((item) => (
            <div
              key={item.id}
              className="flex items-center justify-between gap-3 px-3.5 py-2.5 transition-colors hover:bg-panel-inset/50"
            >
              <div className="min-w-0 flex-1 space-y-0.5">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="truncate text-xs font-semibold text-ink">{item.name}</span>
                  <Badge tone="neutral">{item.category}</Badge>
                  <Status value={item.status} />
                </div>
                <p className="truncate text-[11px] text-muted">{formatCatalogSummary(item, locale, copy)}</p>
              </div>
              {item.links.length > 0 ? (
                <div className="flex shrink-0 items-center gap-1">
                  {item.links.map((link) => {
                    const text = localizeLinkLabel(link.label, locale)
                    return (
                      <a
                        key={link.href}
                        href={link.href}
                        target="_blank"
                        rel="noreferrer"
                        title={text}
                        className="inline-flex h-7 items-center gap-1 rounded border border-line bg-panel px-2 text-[11px] font-medium text-ink transition-colors hover:bg-neutral-soft"
                      >
                        <span>{text}</span>
                        <ExternalLink className="h-3 w-3 text-muted" aria-hidden="true" />
                      </a>
                    )
                  })}
                </div>
              ) : null}
            </div>
          ))}
        </div>
      )}
    </section>
  )
}

function RecentAuditStrip({ entries, copy }: { entries: RecentAuditItem[]; copy: InfraCopy }) {
  if (entries.length === 0) return null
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
      <div className="divide-y divide-line">
        {entries.slice(0, 5).map((entry) => (
          <div key={entry.id} className="flex flex-wrap items-center justify-between gap-2 px-3.5 py-2 text-xs">
            <div className="flex min-w-0 items-center gap-2">
              <Status value={entry.status} />
              <Badge tone="neutral">{entry.plugin_id}</Badge>
              <span className="font-mono font-medium text-ink">{entry.action_id}</span>
              <span className="truncate font-mono text-muted">{entry.target}</span>
            </div>
            <div className="flex shrink-0 items-center gap-2 text-muted">
              <span>{entry.actor}</span>
              <RelativeTime value={entry.occurred_at} />
            </div>
          </div>
        ))}
      </div>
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
      return (
        item.name.toLowerCase().includes(query)
        || item.category.toLowerCase().includes(query)
        || item.summary.toLowerCase().includes(query)
        || (item.workload_ref?.toLowerCase().includes(query) ?? false)
      )
    })
  }, [categoryFilter, searchQuery, snapshot?.catalog])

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

  const k8sSnap = snapshot.kubernetes
  const k8sSucceeded = k8sSnap?.pods_succeeded ?? 0
  const k8sUnhealthy = k8sSnap?.pods_unhealthy ?? 0
  const k8sValue = k8sAvailable && k8sSnap
    ? k8sSucceeded > 0
      ? `${k8sSnap.pods_running} ${copy.runningWord}`
      : `${k8sSnap.pods_running} / ${k8sSnap.pods_total}`
    : copy.unavailable
  const k8sDetail = k8sAvailable && k8sSnap
    ? `${k8sSnap.nodes_ready}/${k8sSnap.nodes_total} ${copy.nodesWord}${
        k8sSucceeded > 0
          ? ` · ${k8sSucceeded} ${copy.succeededWord}`
          : ` · ${k8sSnap.warning_events} ${copy.warningsWord}`
      }`
    : undefined

  const go = (route: string) => navigate(pathFor(route))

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
          value={k8sValue}
          tone={k8sAvailable && k8sUnhealthy > 0 ? "warning" : "default"}
          detail={k8sDetail}
          role={k8sAvailable ? "link" : undefined}
          tabIndex={k8sAvailable ? 0 : undefined}
          onClick={k8sAvailable ? () => go("/p/kubernetes") : undefined}
          onKeyDown={k8sAvailable ? (e) => activateOnEnterOrSpace(e, () => go("/p/kubernetes")) : undefined}
          className={k8sAvailable ? "cursor-pointer transition-colors hover:border-accent/50" : undefined}
        />
        <StatTile
          label={copy.argocdTile}
          value={
            argocdAvailable && snapshot.argocd
              ? `${snapshot.argocd.synced} / ${snapshot.argocd.total}`
              : copy.unavailable
          }
          tone={
            argocdAvailable && snapshot.argocd
              ? (snapshot.argocd.degraded ?? 0) > 0
                ? "danger"
                : (snapshot.argocd.out_of_sync ?? snapshot.argocd.total - snapshot.argocd.synced) > 0
                  ? "warning"
                  : "default"
              : "default"
          }
          detail={
            argocdAvailable && snapshot.argocd
              ? `${snapshot.argocd.healthy}/${snapshot.argocd.total} ${copy.healthyWord}`
              : undefined
          }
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
          onClick={alertsAvailable ? () => go("/p/observability") : undefined}
          onKeyDown={alertsAvailable ? (e) => activateOnEnterOrSpace(e, () => go("/p/observability")) : undefined}
          className={alertsAvailable ? "cursor-pointer transition-colors hover:border-accent/50" : undefined}
        />
      </StatGrid>

      <div className="grid grid-cols-1 items-start gap-4 lg:grid-cols-12">
        <div className="flex flex-col gap-4 lg:col-span-7">
          <TopologyPanel
            hosts={snapshot.topology}
            copy={copy}
            onOpenProxmox={() => go("/p/proxmox")}
            onOpenK8s={() => go("/p/kubernetes")}
          />
          <RecentAuditStrip entries={snapshot.recent_audit} copy={copy} />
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
        />
      </div>
    </div>
  )
}
