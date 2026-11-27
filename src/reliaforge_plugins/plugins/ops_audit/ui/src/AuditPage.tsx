import {
  Badge,
  Button,
  Card,
  CardContent,
  CardHeader,
  DataTable,
  PageHeader,
  StatePanel,
  apiFetch,
  useLocale,
  type ActionRiskLevel,
  type DataTableColumn,
  type PluginPageProps,
} from "@reliaforge/plugin-sdk"
import { AlertTriangle, CheckCircle2, Database, RefreshCw, ShieldAlert, X } from "lucide-react"
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { getAuditCopy } from "./i18n"
import type {
  AuditEntriesResponse,
  AuditEntry,
  AuditFilters,
  AuditStatus,
  AuditSummaryResponse,
} from "./types"

const PAGE_LIMIT = 50
const EMPTY_FILTERS: AuditFilters = { plugin: "", actor: "", risk: "", status: "" }
const KNOWN_PLUGINS = [
  "platform",
  "proxmox",
  "kubernetes",
  "observability",
  "gitops_argocd",
  "infra_overview",
  "ops_audit",
]

function riskTone(risk: ActionRiskLevel): "success" | "warning" | "danger" {
  if (risk === "safe") return "success"
  if (risk === "reversible") return "warning"
  return "danger"
}

function statusTone(status: AuditStatus): "success" | "warning" | "danger" {
  if (status === "succeeded") return "success"
  if (status === "blocked") return "warning"
  return "danger"
}

function formatTimestamp(iso: string, locale: "en" | "zh"): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  return date.toLocaleString(locale === "zh" ? "zh-CN" : "en-US", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  })
}

function buildEntriesPath(filters: AuditFilters, offset: number): string {
  const params = new URLSearchParams()
  if (filters.plugin.trim()) params.set("plugin", filters.plugin.trim())
  if (filters.actor.trim()) params.set("actor", filters.actor.trim())
  if (filters.risk) params.set("risk", filters.risk)
  if (filters.status) params.set("status", filters.status)
  params.set("limit", String(PAGE_LIMIT))
  params.set("offset", String(offset))
  return `/plugins/ops_audit/entries?${params.toString()}`
}

export function AuditPage(_props: PluginPageProps) {
  const { locale } = useLocale()
  const copy = getAuditCopy(locale)

  const [summary, setSummary] = useState<AuditSummaryResponse | null>(null)
  const [entriesData, setEntriesData] = useState<AuditEntriesResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  const [draftActor, setDraftActor] = useState("")
  const [filters, setFilters] = useState<AuditFilters>(EMPTY_FILTERS)
  const [offset, setOffset] = useState(0)

  const [selectedEntry, setSelectedEntry] = useState<AuditEntry | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const listRequestIdRef = useRef(0)
  const detailRequestIdRef = useRef(0)

  const closeDetail = useCallback(() => {
    detailRequestIdRef.current += 1
    setSelectedEntry(null)
    setDetailLoading(false)
  }, [])

  const loadAudit = useCallback(async () => {
    const reqId = ++listRequestIdRef.current
    setLoading(true)
    setError(null)
    try {
      const [summaryPayload, entriesPayload] = await Promise.all([
        apiFetch<AuditSummaryResponse>("/plugins/ops_audit/summary"),
        apiFetch<AuditEntriesResponse>(buildEntriesPath(filters, offset)),
      ])
      if (reqId !== listRequestIdRef.current) return
      setSummary(summaryPayload)
      setEntriesData(entriesPayload)
    } catch (err) {
      if (reqId !== listRequestIdRef.current) return
      setError(err instanceof Error ? err.message : copy.errorFallback)
    } finally {
      if (reqId === listRequestIdRef.current) {
        setLoading(false)
      }
    }
  }, [copy.errorFallback, filters, offset])

  useEffect(() => {
    void loadAudit()
  }, [loadAudit])

  useEffect(() => {
    if (!selectedEntry) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") closeDetail()
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [closeDetail, selectedEntry])

  const inspectEntry = useCallback(async (entry: AuditEntry) => {
    const reqId = ++detailRequestIdRef.current
    setSelectedEntry(entry)
    setDetailLoading(true)
    try {
      const detail = await apiFetch<AuditEntry>(`/plugins/ops_audit/entries/${encodeURIComponent(entry.id)}`)
      if (reqId !== detailRequestIdRef.current) return
      setSelectedEntry(detail)
    } catch {
      // Keep row snapshot if detail refresh fails.
    } finally {
      if (reqId === detailRequestIdRef.current) {
        setDetailLoading(false)
      }
    }
  }, [])

  const pluginOptions = useMemo(() => {
    const dynamic = (entriesData?.entries ?? []).map((item) => item.plugin_id)
    return Array.from(new Set([...KNOWN_PLUGINS, ...dynamic])).sort()
  }, [entriesData])

  const columns = useMemo<DataTableColumn<AuditEntry>[]>(
    () => [
      {
        id: "occurred_at",
        header: copy.colTime,
        accessor: (row) => row.occurred_at,
        numeric: true,
        cell: (row) => (
          <span className="whitespace-nowrap font-mono text-xs text-muted tabular-nums">
            {formatTimestamp(row.occurred_at, locale)}
          </span>
        ),
      },
      {
        id: "plugin_id",
        header: copy.colPlugin,
        accessor: (row) => row.plugin_id,
        cell: (row) => <Badge tone="neutral">{row.plugin_id}</Badge>,
      },
      {
        id: "action_id",
        header: copy.colAction,
        accessor: (row) => row.action_id,
        cell: (row) => (
          <div>
            <p className="font-mono text-xs font-semibold text-ink">{row.action_id}</p>
            <p className="mt-0.5 line-clamp-1 text-xs text-muted">{row.summary}</p>
          </div>
        ),
      },
      {
        id: "target",
        header: copy.colTarget,
        accessor: (row) => row.target,
        cell: (row) => <span className="font-mono text-xs text-ink">{row.target}</span>,
      },
      {
        id: "actor",
        header: copy.colActor,
        accessor: (row) => row.actor,
        cell: (row) => <span className="text-xs font-medium text-ink">{row.actor}</span>,
      },
      {
        id: "risk",
        header: copy.colRisk,
        accessor: (row) => row.risk,
        cell: (row) => <Badge tone={riskTone(row.risk)}>{copy.riskLabels[row.risk]}</Badge>,
      },
      {
        id: "status",
        header: copy.colStatus,
        accessor: (row) => row.status,
        cell: (row) => <Badge tone={statusTone(row.status)}>{copy.statusLabels[row.status]}</Badge>,
      },
    ],
    [copy, locale],
  )

  if (loading && !summary && !entriesData) {
    return <StatePanel kind="loading" title={copy.loadingTitle} description={copy.loadingDescription} />
  }

  if (error && !entriesData) {
    return (
      <StatePanel
        kind="error"
        title={copy.errorTitle}
        description={error}
        onRetry={loadAudit}
      />
    )
  }

  const total = entriesData?.total ?? 0
  const entries = entriesData?.entries ?? []
  const attentionCount = (summary?.last_24h.failed ?? 0) + (summary?.last_24h.blocked ?? 0)
  const rangeStart = total === 0 ? 0 : offset + 1
  const rangeEnd = Math.min(offset + entries.length, total)

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow={copy.eyebrow}
        title={copy.title}
        description={copy.description}
        actions={
          <Button variant="secondary" disabled={loading} onClick={() => void loadAudit()}>
            <RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} aria-hidden="true" />
            {copy.refresh}
          </Button>
        }
      />

      {summary && !summary.persistent ? (
        <div
          role="alert"
          data-testid="audit-memory-warning"
          className="flex items-start gap-3 rounded-lg border border-warning-ink/25 bg-warning-soft px-4 py-3 text-xs text-warning-ink"
        >
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
          <div>
            <p className="font-semibold">{copy.memoryWarningTitle}</p>
            <p className="mt-0.5 opacity-90">{copy.memoryWarningBody}</p>
          </div>
        </div>
      ) : null}

      {error ? (
        <div role="alert" className="rounded-lg border border-danger-ink/20 bg-danger-soft px-4 py-3 text-xs text-danger-ink">
          {error}
        </div>
      ) : null}

      <section className="overflow-hidden rounded-lg border border-line bg-panel" data-testid="audit-summary-bar">
        <div className="grid grid-cols-2 md:grid-cols-5">
          <div className="flex items-center gap-3 border-b border-line px-4 py-3.5 odd:border-r md:border-b-0 md:border-r">
            <span className="grid h-8 w-8 shrink-0 place-items-center rounded-md bg-accent-soft text-accent">
              <Database className="h-4 w-4" aria-hidden="true" />
            </span>
            <div className="min-w-0">
              <p className="text-[11px] text-muted">{copy.storageMode}</p>
              <div className="mt-1">
                <Badge tone={summary?.persistent ? "success" : "warning"}>
                  {summary?.persistent ? copy.storagePersistent : copy.storageMemory}
                </Badge>
              </div>
            </div>
          </div>

          <div className="flex items-center gap-3 border-b border-line px-4 py-3.5 md:border-b-0 md:border-r">
            <div className="min-w-0">
              <p className="text-[11px] text-muted">{copy.totalEntries}</p>
              <p className="mt-1 text-lg font-semibold tabular-nums text-ink">
                {summary?.total_entries ?? 0}
              </p>
            </div>
          </div>

          <div className="flex items-center gap-3 border-b border-line px-4 py-3.5 odd:border-r md:border-b-0 md:border-r">
            <div className="min-w-0">
              <p className="text-[11px] text-muted">{copy.last24hTotal}</p>
              <p className="mt-1 text-lg font-semibold tabular-nums text-ink">
                {summary?.last_24h.total ?? 0}
              </p>
            </div>
          </div>

          <div className="flex items-center gap-3 border-b border-line px-4 py-3.5 md:border-b-0 md:border-r">
            <span className="grid h-8 w-8 shrink-0 place-items-center rounded-md bg-success-soft text-success-ink">
              <CheckCircle2 className="h-4 w-4" aria-hidden="true" />
            </span>
            <div className="min-w-0">
              <p className="text-[11px] text-muted">{copy.last24hSucceeded}</p>
              <p className="mt-1 text-lg font-semibold tabular-nums text-success-ink">
                {summary?.last_24h.succeeded ?? 0}
              </p>
            </div>
          </div>

          <div className="col-span-2 flex items-center gap-3 px-4 py-3.5 md:col-span-1">
            <span
              className={`grid h-8 w-8 shrink-0 place-items-center rounded-md ${
                attentionCount > 0 ? "bg-danger-soft text-danger-ink" : "bg-neutral-soft text-neutral-ink"
              }`}
            >
              <ShieldAlert className="h-4 w-4" aria-hidden="true" />
            </span>
            <div className="min-w-0">
              <p className="text-[11px] text-muted">{copy.last24hAttention}</p>
              <p className="mt-1 text-lg font-semibold tabular-nums text-ink">
                {(summary?.last_24h.failed ?? 0)} / {(summary?.last_24h.blocked ?? 0)}
              </p>
            </div>
          </div>
        </div>
      </section>

      <Card>
        <CardContent className="py-4">
          <form
            className="grid gap-3 sm:grid-cols-2 lg:grid-cols-[1fr_1fr_1fr_1fr_auto]"
            onSubmit={(event) => {
              event.preventDefault()
              setOffset(0)
              setFilters((prev) => ({ ...prev, actor: draftActor }))
            }}
          >
            <label className="space-y-1 text-xs">
              <span className="font-medium text-muted">{copy.filterPlugin}</span>
              <select
                aria-label={copy.filterPlugin}
                value={filters.plugin}
                onChange={(event) => {
                  setOffset(0)
                  setFilters((prev) => ({ ...prev, plugin: event.target.value }))
                }}
                className="w-full rounded-md border border-line bg-canvas px-2.5 py-2 text-xs text-ink focus:border-accent focus:outline-none focus:ring-2 focus:ring-accent/30"
              >
                <option value="">{copy.allPlugins}</option>
                {pluginOptions.map((item) => (
                  <option key={item} value={item}>
                    {item}
                  </option>
                ))}
              </select>
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-medium text-muted">{copy.filterActor}</span>
              <input
                type="text"
                aria-label={copy.filterActor}
                value={draftActor}
                onChange={(event) => setDraftActor(event.target.value)}
                placeholder={copy.filterActorPlaceholder}
                className="w-full rounded-md border border-line bg-canvas px-2.5 py-2 text-xs text-ink placeholder:text-muted focus:border-accent focus:outline-none focus:ring-2 focus:ring-accent/30"
              />
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-medium text-muted">{copy.filterRisk}</span>
              <select
                aria-label={copy.filterRisk}
                value={filters.risk}
                onChange={(event) => {
                  setOffset(0)
                  setFilters((prev) => ({ ...prev, risk: event.target.value }))
                }}
                className="w-full rounded-md border border-line bg-canvas px-2.5 py-2 text-xs text-ink focus:border-accent focus:outline-none focus:ring-2 focus:ring-accent/30"
              >
                <option value="">{copy.allRisks}</option>
                <option value="safe">{copy.riskLabels.safe}</option>
                <option value="reversible">{copy.riskLabels.reversible}</option>
                <option value="sensitive">{copy.riskLabels.sensitive}</option>
                <option value="destructive">{copy.riskLabels.destructive}</option>
              </select>
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-medium text-muted">{copy.filterStatus}</span>
              <select
                aria-label={copy.filterStatus}
                value={filters.status}
                onChange={(event) => {
                  setOffset(0)
                  setFilters((prev) => ({ ...prev, status: event.target.value }))
                }}
                className="w-full rounded-md border border-line bg-canvas px-2.5 py-2 text-xs text-ink focus:border-accent focus:outline-none focus:ring-2 focus:ring-accent/30"
              >
                <option value="">{copy.allStatuses}</option>
                <option value="succeeded">{copy.statusLabels.succeeded}</option>
                <option value="failed">{copy.statusLabels.failed}</option>
                <option value="blocked">{copy.statusLabels.blocked}</option>
              </select>
            </label>

            <div className="flex items-end gap-2">
              <Button type="submit" variant="primary" size="small">
                {copy.applyFilters}
              </Button>
              <Button
                type="button"
                variant="secondary"
                size="small"
                onClick={() => {
                  setDraftActor("")
                  setOffset(0)
                  setFilters(EMPTY_FILTERS)
                }}
              >
                {copy.resetFilters}
              </Button>
            </div>
          </form>
        </CardContent>
      </Card>

      <DataTable
        columns={columns}
        rows={entries}
        rowKey={(row) => row.id}
        searchable
        searchPlaceholder={copy.searchPlaceholder}
        loading={loading}
        emptyTitle={copy.emptyTitle}
        emptyDescription={copy.emptyDescription}
        initialSortColumnId="occurred_at"
        initialSortDirection="desc"
        onRowClick={(row) => void inspectEntry(row)}
        data-testid="audit-entries-table"
      />

      {total > 0 ? (
        <div className="flex flex-wrap items-center justify-between gap-3 text-xs text-muted">
          <span className="tabular-nums">
            {copy.showingRange
              .replace("{start}", String(rangeStart))
              .replace("{end}", String(rangeEnd))
              .replace("{total}", String(total))}
          </span>
          <div className="flex items-center gap-2">
            <Button
              type="button"
              variant="secondary"
              size="small"
              disabled={offset === 0 || loading}
              onClick={() => setOffset((prev) => Math.max(0, prev - PAGE_LIMIT))}
            >
              {copy.prevPage}
            </Button>
            <Button
              type="button"
              variant="secondary"
              size="small"
              disabled={offset + PAGE_LIMIT >= total || loading}
              onClick={() => setOffset((prev) => prev + PAGE_LIMIT)}
            >
              {copy.nextPage}
            </Button>
          </div>
        </div>
      ) : null}

      {selectedEntry ? (
        <Card data-testid="audit-entry-detail">
          <CardHeader className="flex flex-row items-center justify-between space-y-0">
            <div>
              <p className="font-mono text-[11px] text-muted">{selectedEntry.id}</p>
              <h2 className="mt-0.5 text-sm font-semibold text-ink">{copy.detailTitle}</h2>
            </div>
            <Button type="button" variant="ghost" size="small" onClick={closeDetail} aria-label={copy.detailClose}>
              <X className="h-4 w-4" aria-hidden="true" />
              {copy.detailClose}
            </Button>
          </CardHeader>
          <CardContent className="space-y-4">
            {detailLoading ? <p className="text-xs text-muted">{copy.detailLoading}</p> : null}
            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
              <div className="rounded-md border border-line bg-canvas p-3">
                <p className="text-[11px] text-muted">{copy.colPlugin}</p>
                <p className="mt-1 font-mono text-xs font-semibold text-ink">{selectedEntry.plugin_id}</p>
              </div>
              <div className="rounded-md border border-line bg-canvas p-3">
                <p className="text-[11px] text-muted">{copy.colAction}</p>
                <p className="mt-1 font-mono text-xs font-semibold text-ink">{selectedEntry.action_id}</p>
              </div>
              <div className="rounded-md border border-line bg-canvas p-3">
                <p className="text-[11px] text-muted">{copy.colActor}</p>
                <p className="mt-1 text-xs font-semibold text-ink">{selectedEntry.actor}</p>
              </div>
              <div className="rounded-md border border-line bg-canvas p-3">
                <p className="text-[11px] text-muted">{copy.colTarget}</p>
                <p className="mt-1 break-all font-mono text-xs font-semibold text-ink">{selectedEntry.target}</p>
              </div>
            </div>
            <div>
              <p className="text-xs font-medium text-muted">{copy.detailSummary}</p>
              <p className="mt-1 text-sm text-ink">{selectedEntry.summary}</p>
            </div>
            <div>
              <p className="text-xs font-medium text-muted">{copy.detailMetadata}</p>
              <pre className="mt-1.5 max-h-64 overflow-auto rounded-md border border-line bg-inverse p-3 font-mono text-xs leading-5 text-code-ink tabular-nums">
                {JSON.stringify(selectedEntry.metadata ?? {}, null, 2)}
              </pre>
            </div>
          </CardContent>
        </Card>
      ) : null}
    </div>
  )
}
