import {
  Badge,
  Button,
  Card,
  CardContent,
  CardHeader,
  PageHeader,
  PluginLink,
  StatePanel,
  apiFetch,
  useLocale,
  type PluginPageProps,
  type PluginWidgetProps,
} from "@reliaforge/plugin-sdk"
import {
  Activity,
  ArrowRight,
  Boxes,
  ExternalLink,
  GitBranch,
  Layers,
  RefreshCw,
  Search,
  Server,
} from "lucide-react"
import { useCallback, useEffect, useMemo, useState } from "react"
import { getInfraCopy } from "./i18n"
import type { InfraSnapshotResponse } from "./types"

function statusTone(status: string): "success" | "warning" | "danger" | "neutral" {
  if (status === "healthy" || status === "online" || status === "running") return "success"
  if (status === "degraded") return "warning"
  if (status === "unavailable" || status === "offline" || status === "stopped") return "neutral"
  if (status === "error" || status === "failed") return "danger"
  return "neutral"
}

const WORKSPACE_PLUGINS = new Set([
  "proxmox",
  "kubernetes",
  "observability",
  "gitops_argocd",
  "ops_audit",
])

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
      <div className="flex items-center justify-between gap-3 rounded-md border border-danger-ink/20 bg-danger-soft px-3 py-2 text-xs text-danger-ink">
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
    <div className="space-y-4" data-testid="infra-health-widget">
      <div className="flex flex-wrap items-center gap-2">
        {snapshot.providers.map((provider) => (
          <div
            key={provider.id}
            className="inline-flex items-center gap-2 rounded-md border border-line bg-canvas px-2.5 py-1.5 text-xs"
          >
            <span className="font-mono font-semibold text-ink">{provider.id}</span>
            <Badge tone={statusTone(provider.status)}>{provider.status}</Badge>
            <span className="text-muted">{provider.summary}</span>
          </div>
        ))}
      </div>

      <div className="grid gap-3 sm:grid-cols-3">
        <div className="rounded-md border border-line bg-canvas p-3">
          <div className="flex items-center gap-1.5 text-xs font-medium text-muted">
            <Boxes className="h-3.5 w-3.5 text-accent" aria-hidden="true" />
            <span>{copy.k8sTile}</span>
          </div>
          <p className="mt-1.5 text-sm font-semibold tabular-nums text-ink">
            {k8sAvailable && snapshot.kubernetes
              ? copy.k8sDetail
                  .replace("{nr}", String(snapshot.kubernetes.nodes_ready))
                  .replace("{nt}", String(snapshot.kubernetes.nodes_total))
                  .replace("{pr}", String(snapshot.kubernetes.pods_running))
                  .replace("{pt}", String(snapshot.kubernetes.pods_total))
                  .replace("{w}", String(snapshot.kubernetes.warning_events))
              : copy.unavailable}
          </p>
        </div>

        <div className="rounded-md border border-line bg-canvas p-3">
          <div className="flex items-center gap-1.5 text-xs font-medium text-muted">
            <GitBranch className="h-3.5 w-3.5 text-accent" aria-hidden="true" />
            <span>{copy.argocdTile}</span>
          </div>
          <p className="mt-1.5 text-sm font-semibold tabular-nums text-ink">
            {argocdAvailable && snapshot.argocd
              ? copy.argocdDetail
                  .replace("{synced}", String(snapshot.argocd.synced))
                  .replace("{healthy}", String(snapshot.argocd.healthy))
                  .replace(/\{total\}/g, String(snapshot.argocd.total))
              : copy.unavailable}
          </p>
        </div>

        <div className="rounded-md border border-line bg-canvas p-3">
          <div className="flex items-center gap-1.5 text-xs font-medium text-muted">
            <Activity className="h-3.5 w-3.5 text-accent" aria-hidden="true" />
            <span>{copy.alertsTile}</span>
          </div>
          <p className="mt-1.5 text-sm font-semibold tabular-nums text-ink">
            {alertsAvailable && snapshot.alerts
              ? copy.alertsDetail
                  .replace("{firing}", String(snapshot.alerts.firing))
                  .replace("{silenced}", String(snapshot.alerts.silenced))
              : copy.unavailable}
          </p>
        </div>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
        <span className="font-mono text-[11px] text-muted tabular-nums">
          {copy.generatedAt}: {snapshot.generated_at}
        </span>
        <PluginLink
          pluginId="infra_overview"
          to=""
          className="inline-flex items-center gap-1.5 text-xs font-semibold text-accent hover:underline"
        >
          <span>{copy.openWorkspace}</span>
          <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
        </PluginLink>
      </div>
    </div>
  )
}

export function InfraOverviewPage(_props: PluginPageProps) {
  const { locale } = useLocale()
  const copy = getInfraCopy(locale)

  const [snapshot, setSnapshot] = useState<InfraSnapshotResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [categoryFilter, setCategoryFilter] = useState("")
  const [searchQuery, setSearchQuery] = useState("")

  const loadSnapshot = useCallback(async () => {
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
    return <StatePanel kind="loading" title={copy.loadingTitle} description={copy.loadingDescription} />
  }

  if (error && !snapshot) {
    return <StatePanel kind="error" title={copy.errorTitle} description={error} onRetry={loadSnapshot} />
  }

  if (!snapshot) return null

  const providerStatuses = new Map(snapshot.providers.map((p) => [p.id, p.status]))
  const k8sAvailable = snapshot.kubernetes !== null && providerStatuses.get("kubernetes") !== "unavailable"
  const argocdAvailable = snapshot.argocd !== null && providerStatuses.get("gitops_argocd") !== "unavailable"
  const alertsAvailable = snapshot.alerts !== null && providerStatuses.get("observability") !== "unavailable"

  return (
    <div className="space-y-8">
      <PageHeader
        eyebrow={copy.eyebrow}
        title={copy.title}
        description={copy.description}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-mono text-xs text-muted tabular-nums">
              {copy.generatedAt}: {snapshot.generated_at}
            </span>
            <Button variant="secondary" disabled={loading} onClick={() => void loadSnapshot()}>
              <RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} aria-hidden="true" />
              {copy.refresh}
            </Button>
          </div>
        }
      />

      {error ? (
        <div role="alert" className="rounded-lg border border-danger-ink/20 bg-danger-soft px-4 py-3 text-xs text-danger-ink">
          {error}
        </div>
      ) : null}

      {snapshot.platform_links.length > 0 ? (
        <section className="space-y-2.5" data-testid="infra-platform-links">
          <h2 className="text-xs font-bold uppercase tracking-[0.16em] text-muted">
            {copy.platformLinksHeading}
          </h2>
          <div className="flex flex-wrap gap-2">
            {snapshot.platform_links.map((link) => (
              <a
                key={link.href}
                href={link.href}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1.5 rounded-md border border-line bg-panel px-3 py-1.5 text-xs font-medium text-ink transition-colors hover:bg-neutral-soft"
              >
                <ExternalLink className="h-3.5 w-3.5 text-accent" aria-hidden="true" />
                {link.label}
              </a>
            ))}
          </div>
        </section>
      ) : null}

      <section className="space-y-2.5" data-testid="infra-providers">
        <h2 className="text-xs font-bold uppercase tracking-[0.16em] text-muted">
          {copy.providersHeading}
        </h2>
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          {snapshot.providers.map((provider) => {
            const isAvailable = provider.status !== "unavailable"
            const inner = (
              <div
                className={`flex items-start justify-between gap-2 rounded-lg border border-line bg-panel p-3.5 ${
                  isAvailable ? "transition-colors hover:bg-neutral-soft/40" : "opacity-75"
                }`}
              >
                <div className="min-w-0">
                  <p className="font-mono text-xs font-semibold text-ink">{provider.id}</p>
                  <p className="mt-1 truncate text-xs text-muted">{provider.summary}</p>
                </div>
                <Badge tone={statusTone(provider.status)}>{provider.status}</Badge>
              </div>
            )
            return isAvailable && WORKSPACE_PLUGINS.has(provider.id) ? (
              <PluginLink key={provider.id} pluginId={provider.id} to="" className="block">
                {inner}
              </PluginLink>
            ) : (
              <div key={provider.id}>{inner}</div>
            )
          })}
        </div>
      </section>

      <section className="grid gap-4 md:grid-cols-3" data-testid="infra-summary-tiles">
        <Card>
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <span className="text-xs font-semibold text-muted">{copy.k8sTile}</span>
            {k8sAvailable ? (
              <PluginLink pluginId="kubernetes" to="" className="text-xs font-semibold text-accent hover:underline">
                →
              </PluginLink>
            ) : null}
          </CardHeader>
          <CardContent className="pt-3">
            {k8sAvailable && snapshot.kubernetes ? (
              <div className="space-y-1">
                <p className="text-2xl font-semibold tabular-nums text-ink">
                  {snapshot.kubernetes.pods_running} / {snapshot.kubernetes.pods_total}
                </p>
                <p className="text-xs tabular-nums text-muted">
                  {copy.k8sDetail
                    .replace("{nr}", String(snapshot.kubernetes.nodes_ready))
                    .replace("{nt}", String(snapshot.kubernetes.nodes_total))
                    .replace("{pr}", String(snapshot.kubernetes.pods_running))
                    .replace("{pt}", String(snapshot.kubernetes.pods_total))
                    .replace("{w}", String(snapshot.kubernetes.warning_events))}
                </p>
              </div>
            ) : (
              <p className="text-xs text-muted">{copy.unavailable}</p>
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <span className="text-xs font-semibold text-muted">{copy.argocdTile}</span>
            {argocdAvailable ? (
              <PluginLink pluginId="gitops_argocd" to="" className="text-xs font-semibold text-accent hover:underline">
                →
              </PluginLink>
            ) : null}
          </CardHeader>
          <CardContent className="pt-3">
            {argocdAvailable && snapshot.argocd ? (
              <div className="space-y-1">
                <p className="text-2xl font-semibold tabular-nums text-ink">
                  {snapshot.argocd.synced} / {snapshot.argocd.total}
                </p>
                <p className="text-xs tabular-nums text-muted">
                  {copy.argocdDetail
                    .replace("{synced}", String(snapshot.argocd.synced))
                    .replace("{healthy}", String(snapshot.argocd.healthy))
                    .replace(/\{total\}/g, String(snapshot.argocd.total))}
                </p>
              </div>
            ) : (
              <p className="text-xs text-muted">{copy.unavailable}</p>
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <span className="text-xs font-semibold text-muted">{copy.alertsTile}</span>
            {alertsAvailable ? (
              <PluginLink pluginId="observability" to="" className="text-xs font-semibold text-accent hover:underline">
                →
              </PluginLink>
            ) : null}
          </CardHeader>
          <CardContent className="pt-3">
            {alertsAvailable && snapshot.alerts ? (
              <div className="space-y-1">
                <p className={`text-2xl font-semibold tabular-nums ${snapshot.alerts.firing > 0 ? "text-danger-ink" : "text-ink"}`}>
                  {snapshot.alerts.firing}
                </p>
                <p className="text-xs tabular-nums text-muted">
                  {copy.alertsDetail
                    .replace("{firing}", String(snapshot.alerts.firing))
                    .replace("{silenced}", String(snapshot.alerts.silenced))}
                </p>
              </div>
            ) : (
              <p className="text-xs text-muted">{copy.unavailable}</p>
            )}
          </CardContent>
        </Card>
      </section>

      <section className="space-y-3" data-testid="infra-topology">
        <div className="flex items-center gap-2">
          <Layers className="h-4 w-4 text-accent" aria-hidden="true" />
          <h2 className="text-sm font-semibold text-ink">{copy.topologyHeading}</h2>
        </div>

        {snapshot.topology.length === 0 ? (
          <p className="rounded-lg border border-line bg-panel px-4 py-6 text-center text-xs text-muted">
            {copy.topologyEmpty}
          </p>
        ) : (
          <div className="grid gap-4 lg:grid-cols-2">
            {snapshot.topology.map((host) => (
              <Card key={host.host}>
                <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2 space-y-0">
                  <div className="flex items-center gap-2">
                    <Server className="h-4 w-4 text-accent" aria-hidden="true" />
                    <PluginLink pluginId="proxmox" to="" className="font-mono text-sm font-semibold text-ink hover:text-accent">
                      {host.host}
                    </PluginLink>
                  </div>
                  <div className="flex items-center gap-2 text-xs tabular-nums">
                    <span className="text-muted">
                      {copy.hostCpu} {(host.cpu_ratio * 100).toFixed(0)}%
                    </span>
                    <span className="text-muted">
                      {copy.hostMem} {(host.mem_ratio * 100).toFixed(0)}%
                    </span>
                    <Badge tone={statusTone(host.status)}>{host.status}</Badge>
                  </div>
                </CardHeader>
                <CardContent className="space-y-2 pt-3">
                  {host.guests.map((guest) => (
                    <div
                      key={`${guest.kind}-${guest.vmid}`}
                      className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-line bg-canvas px-3 py-2 text-xs"
                    >
                      <div className="flex items-center gap-2">
                        <span className="font-mono text-muted tabular-nums">{guest.vmid}</span>
                        <Badge tone="neutral">{guest.kind.toUpperCase()}</Badge>
                        <span className="font-medium text-ink">{guest.name}</span>
                      </div>
                      <div className="flex items-center gap-2">
                        {guest.k8s_node ? (
                          <PluginLink
                            pluginId="kubernetes"
                            to=""
                            className="inline-flex items-center gap-1 rounded border border-line bg-panel px-2 py-0.5 font-mono text-[11px] text-accent hover:underline"
                          >
                            {copy.k8sNodeTag}: {guest.k8s_node}
                          </PluginLink>
                        ) : null}
                        <Badge tone={statusTone(guest.status)}>{guest.status}</Badge>
                      </div>
                    </div>
                  ))}
                </CardContent>
              </Card>
            ))}
          </div>
        )}
      </section>

      <section className="space-y-3" data-testid="infra-catalog">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2 className="text-sm font-semibold text-ink">{copy.catalogHeading}</h2>
          <div className="flex flex-wrap items-center gap-2">
            <div className="flex flex-wrap gap-1">
              <button
                type="button"
                onClick={() => setCategoryFilter("")}
                className={`rounded-md px-2.5 py-1 text-xs font-medium ${
                  categoryFilter === "" ? "bg-accent-soft text-accent" : "border border-line bg-panel text-muted hover:text-ink"
                }`}
              >
                {copy.catalogAllCategories}
              </button>
              {categories.map((cat) => (
                <button
                  key={cat}
                  type="button"
                  onClick={() => setCategoryFilter(cat)}
                  className={`rounded-md px-2.5 py-1 text-xs font-medium ${
                    categoryFilter === cat ? "bg-accent-soft text-accent" : "border border-line bg-panel text-muted hover:text-ink"
                  }`}
                >
                  {cat}
                </button>
              ))}
            </div>
            <div className="flex items-center gap-1.5 rounded-md border border-line bg-panel px-2.5 py-1">
              <Search className="h-3.5 w-3.5 text-muted" aria-hidden="true" />
              <input
                type="search"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                placeholder={copy.catalogSearch}
                aria-label={copy.catalogSearch}
                className="w-44 bg-transparent text-xs text-ink placeholder:text-muted focus:outline-none"
              />
            </div>
          </div>
        </div>

        {filteredCatalog.length === 0 ? (
          <p className="rounded-lg border border-line bg-panel px-4 py-6 text-center text-xs text-muted">
            {copy.catalogEmpty}
          </p>
        ) : (
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {filteredCatalog.map((item) => (
              <Card key={item.id}>
                <CardContent className="space-y-3 py-4">
                  <div className="flex items-start justify-between gap-2">
                    <div>
                      <p className="text-[11px] font-semibold uppercase tracking-wider text-muted">
                        {item.category}
                      </p>
                      <h3 className="mt-0.5 text-sm font-semibold text-ink">{item.name}</h3>
                    </div>
                    <Badge tone={statusTone(item.status)}>{item.status}</Badge>
                  </div>
                  <p className="text-xs text-muted">{item.summary}</p>
                  {item.workload_ref ? (
                    <p className="truncate font-mono text-[11px] text-muted">{item.workload_ref}</p>
                  ) : null}
                  {item.links.length > 0 ? (
                    <div className="flex flex-wrap gap-2 pt-1">
                      {item.links.map((link) => (
                        <a
                          key={link.href}
                          href={link.href}
                          target="_blank"
                          rel="noreferrer"
                          className="inline-flex items-center gap-1 rounded border border-line bg-canvas px-2.5 py-1 text-xs font-medium text-accent hover:underline"
                        >
                          <ExternalLink className="h-3 w-3" aria-hidden="true" />
                          {link.label}
                        </a>
                      ))}
                    </div>
                  ) : null}
                </CardContent>
              </Card>
            ))}
          </div>
        )}
      </section>

      <section className="space-y-3" data-testid="infra-recent-audit">
        <div className="flex items-center justify-between gap-2">
          <h2 className="text-sm font-semibold text-ink">{copy.recentAuditHeading}</h2>
          <PluginLink pluginId="ops_audit" to="" className="text-xs font-semibold text-accent hover:underline">
            {copy.viewFullAudit}
          </PluginLink>
        </div>
        {snapshot.recent_audit.length === 0 ? (
          <p className="rounded-lg border border-line bg-panel px-4 py-5 text-center text-xs text-muted">
            {copy.recentAuditEmpty}
          </p>
        ) : (
          <div className="divide-y divide-line overflow-hidden rounded-lg border border-line bg-panel">
            {snapshot.recent_audit.map((entry) => (
              <div key={entry.id} className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5 text-xs">
                <div className="flex items-center gap-2">
                  <Badge tone="neutral">{entry.plugin_id}</Badge>
                  <span className="font-mono font-semibold text-ink">{entry.action_id}</span>
                  <span className="font-mono text-muted">{entry.target}</span>
                </div>
                <div className="flex items-center gap-2">
                  <span className="text-muted">{entry.actor}</span>
                  <Badge tone={statusTone(entry.status)}>{entry.status}</Badge>
                </div>
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  )
}
