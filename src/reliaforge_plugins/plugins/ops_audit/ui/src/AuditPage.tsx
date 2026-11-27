import {
  Badge,
  Button,
  DataTable,
  PageHeader,
  RelativeTime,
  Sheet,
  StatGrid,
  StatTile,
  StatePanel,
  Status,
  apiFetch,
  useLocale,
  type ActionRiskLevel,
  type DataTableColumn,
  type PluginPageProps,
  type StatusTone,
} from "@reliaforge/plugin-sdk"
import { AlertTriangle, CheckCircle2, RefreshCw, RotateCcw, ShieldAlert } from "lucide-react"
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { getAuditCopy } from "./i18n"
import type {
  AuditEntriesResponse,
  AuditEntry,
  AuditFilters,
  AuditSummaryResponse,
} from "./types"

const PAGE_LIMIT = 50
const ACTOR_DEBOUNCE_MS = 250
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

function riskTone(risk: ActionRiskLevel): StatusTone {
  if (risk === "safe") return "success"
  if (risk === "reversible") return "warning"
  return "danger"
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
    if (draftActor === filters.actor) return
    const timer = window.setTimeout(() => {
      setOffset(0)
      setFilters((prev) => ({ ...prev, actor: draftActor }))
    }, ACTOR_DEBOUNCE_MS)
    return () => window.clearTimeout(timer)
  }, [draftActor, filters.actor])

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

  const hasActiveFilters = Boolean(
    filters.plugin || filters.actor || draftActor || filters.risk || filters.status,
  )

  const columns = useMemo<DataTableColumn<AuditEntry>[]>(
    () => [
      {
        id: "occurred_at",
        header: copy.colTime,
        width: "7rem",
        nowrap: true,
        numeric: true,
        accessor: (row) => row.occurred_at,
        cell: (row) => <RelativeTime value={row.occurred_at} className="text-xs text-muted" />,
      },
      {
        id: "plugin_id",
        header: copy.colPlugin,
        width: "8rem",
        nowrap: true,
        accessor: (row) => row.plugin_id,
        cell: (row) => <Badge tone="neutral" className="font-mono">{row.plugin_id}</Badge>,
      },
      {
        id: "action_id",
        header: copy.colAction,
        minWidth: "14rem",
        truncate: true,
        accessor: (row) => `${row.action_id} ${row.summary}`,
        cell: (row) => (
          <div className="min-w-0 truncate">
            <span className="font-mono text-xs font-medium text-ink">{row.action_id}</span>
            {row.summary ? <span className="ml-2 text-xs text-muted">{row.summary}</span> : null}
          </div>
        ),
      },
      {
        id: "target",
        header: copy.colTarget,
        minWidth: "10rem",
        truncate: true,
        hideBelow: "md",
        accessor: (row) => row.target,
        cell: (row) => <span className="font-mono text-xs text-ink">{row.target}</span>,
      },
      {
        id: "actor",
        header: copy.colActor,
        width: "7rem",
        nowrap: true,
        hideBelow: "lg",
        accessor: (row) => row.actor,
        cell: (row) => <span className="text-xs text-ink">{row.actor}</span>,
      },
      {
        id: "risk",
        header: copy.colRisk,
        width: "6.5rem",
        nowrap: true,
        accessor: (row) => row.risk,
        cell: (row) => (
          <Status value={row.risk} tone={riskTone(row.risk)} label={copy.riskLabels[row.risk]} />
        ),
      },
      {
        id: "status",
        header: copy.colStatus,
        width: "6.5rem",
        nowrap: true,
        accessor: (row) => row.status,
        cell: (row) => <Status value={row.status} />,
      },
    ],
    [copy],
  )

  if (loading && !summary && !entriesData) {
    return <StatePanel kind="loading" title={copy.loadingTitle} />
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

  const filterToolbar = (
    <div className="flex flex-wrap items-center gap-1.5">
      <select
        aria-label={copy.filterPlugin}
        value={filters.plugin}
        onChange={(event) => {
          setOffset(0)
          setFilters((prev) => ({ ...prev, plugin: event.target.value }))
        }}
        className="h-7 rounded-md border border-line bg-panel px-2 text-xs text-ink focus:border-accent focus:outline-none"
      >
        <option value="">{copy.allPlugins}</option>
        {pluginOptions.map((item) => (
          <option key={item} value={item}>
            {item}
          </option>
        ))}
      </select>

      <input
        type="text"
        aria-label={copy.filterActor}
        value={draftActor}
        onChange={(event) => setDraftActor(event.target.value)}
        placeholder={copy.filterActorPlaceholder}
        className="h-7 w-28 rounded-md border border-line bg-panel px-2 text-xs text-ink placeholder:text-muted focus:border-accent focus:outline-none sm:w-32"
      />

      <select
        aria-label={copy.filterRisk}
        value={filters.risk}
        onChange={(event) => {
          setOffset(0)
          setFilters((prev) => ({ ...prev, risk: event.target.value }))
        }}
        className="h-7 rounded-md border border-line bg-panel px-2 text-xs text-ink focus:border-accent focus:outline-none"
      >
        <option value="">{copy.allRisks}</option>
        <option value="safe">{copy.riskLabels.safe}</option>
        <option value="reversible">{copy.riskLabels.reversible}</option>
        <option value="sensitive">{copy.riskLabels.sensitive}</option>
        <option value="destructive">{copy.riskLabels.destructive}</option>
      </select>

      <select
        aria-label={copy.filterStatus}
        value={filters.status}
        onChange={(event) => {
          setOffset(0)
          setFilters((prev) => ({ ...prev, status: event.target.value }))
        }}
        className="h-7 rounded-md border border-line bg-panel px-2 text-xs text-ink focus:border-accent focus:outline-none"
      >
        <option value="">{copy.allStatuses}</option>
        <option value="succeeded">{locale === "zh" ? "成功" : "Succeeded"}</option>
        <option value="failed">{locale === "zh" ? "失败" : "Failed"}</option>
        <option value="blocked">{locale === "zh" ? "已拦截" : "Blocked"}</option>
      </select>

      {hasActiveFilters ? (
        <Button
          type="button"
          variant="ghost"
          size="small"
          onClick={() => {
            setDraftActor("")
            setOffset(0)
            setFilters(EMPTY_FILTERS)
          }}
          className="h-7 px-2 text-xs"
        >
          <RotateCcw className="h-3 w-3" aria-hidden="true" />
          {copy.resetFilters}
        </Button>
      ) : null}
    </div>
  )

  return (
    <div className="space-y-4">
      <PageHeader
        title={copy.title}
        meta={
          summary ? (
            <div className="flex flex-wrap items-center gap-2 text-xs tabular-nums" data-testid="audit-header-meta">
              <span className="text-muted">
                {copy.meta24hActions.replace("{count}", String(summary.last_24h.total))}
              </span>
              <span className="text-muted/50" aria-hidden="true">·</span>
              <span className={attentionCount > 0 ? "font-medium text-danger-ink" : "text-muted"}>
                {copy.metaFailed.replace("{count}", String(attentionCount))}
              </span>
            </div>
          ) : undefined
        }
        actions={
          <Button variant="secondary" size="small" disabled={loading} onClick={() => void loadAudit()}>
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} aria-hidden="true" />
            {copy.refresh}
          </Button>
        }
      />

      {summary && !summary.persistent ? (
        <div
          role="alert"
          data-testid="audit-memory-warning"
          className="flex items-start gap-2.5 rounded-lg border border-warning/30 bg-warning-soft px-3.5 py-2.5 text-xs text-warning-ink"
        >
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
          <div>
            <span className="font-semibold">{copy.memoryWarningTitle}: </span>
            <span className="opacity-90">{copy.memoryWarningBody}</span>
          </div>
        </div>
      ) : null}

      {error ? (
        <div role="alert" className="rounded-lg border border-danger/25 bg-danger-soft px-3.5 py-2.5 text-xs text-danger-ink">
          {error}
        </div>
      ) : null}

      <StatGrid data-testid="audit-summary-bar">
        <StatTile label={copy.totalEntries} value={summary?.total_entries ?? 0} />
        <StatTile label={copy.last24hTotal} value={summary?.last_24h.total ?? 0} />
        <StatTile
          label={copy.last24hSucceeded}
          value={summary?.last_24h.succeeded ?? 0}
          tone={(summary?.last_24h.succeeded ?? 0) > 0 ? "success" : "default"}
          icon={<CheckCircle2 className="h-3.5 w-3.5 text-success" aria-hidden="true" />}
        />
        <StatTile
          label={copy.last24hAttention}
          value={attentionCount}
          detail={`${summary?.last_24h.failed ?? 0} / ${summary?.last_24h.blocked ?? 0}`}
          tone={attentionCount > 0 ? "danger" : "default"}
          icon={<ShieldAlert className={`h-3.5 w-3.5 ${attentionCount > 0 ? "text-danger" : "text-muted"}`} aria-hidden="true" />}
        />
      </StatGrid>

      <DataTable
        columns={columns}
        rows={entries}
        rowKey={(row) => row.id}
        density="compact"
        searchable
        searchPlaceholder={copy.searchPlaceholder}
        toolbar={filterToolbar}
        loading={loading}
        emptyTitle={copy.emptyTitle}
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

      <Sheet
        open={selectedEntry !== null}
        onClose={closeDetail}
        title={copy.detailTitle}
        meta={
          selectedEntry ? (
            <>
              <span className="font-mono">{selectedEntry.id}</span>
              <RelativeTime value={selectedEntry.occurred_at} />
              <Status value={selectedEntry.risk} tone={riskTone(selectedEntry.risk)} label={copy.riskLabels[selectedEntry.risk]} />
              <Status value={selectedEntry.status} />
            </>
          ) : undefined
        }
        size="lg"
        data-testid="audit-entry-detail"
      >
        {selectedEntry ? (
          <div data-rf-plugin="ops_audit" className="space-y-4">
            {detailLoading ? <p className="text-xs text-muted">{copy.detailLoading}</p> : null}
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="rounded-md border border-line bg-panel-inset p-3">
                <p className="text-[11px] text-muted">{copy.colPlugin}</p>
                <p className="mt-1 font-mono text-xs font-medium text-ink">{selectedEntry.plugin_id}</p>
              </div>
              <div className="rounded-md border border-line bg-panel-inset p-3">
                <p className="text-[11px] text-muted">{copy.colAction}</p>
                <p className="mt-1 font-mono text-xs font-medium text-ink">{selectedEntry.action_id}</p>
              </div>
              <div className="rounded-md border border-line bg-panel-inset p-3">
                <p className="text-[11px] text-muted">{copy.colActor}</p>
                <p className="mt-1 text-xs font-medium text-ink">{selectedEntry.actor}</p>
              </div>
              <div className="rounded-md border border-line bg-panel-inset p-3">
                <p className="text-[11px] text-muted">{copy.colTarget}</p>
                <p className="mt-1 break-all font-mono text-xs font-medium text-ink">{selectedEntry.target}</p>
              </div>
            </div>
            <div>
              <p className="text-xs font-medium text-muted">{copy.detailSummary}</p>
              <p className="mt-1 text-sm text-ink">{selectedEntry.summary}</p>
            </div>
            <div>
              <p className="text-xs font-medium text-muted">{copy.detailMetadata}</p>
              <pre className="mt-1.5 max-h-72 overflow-auto rounded-md border border-line bg-panel-inset p-3 font-mono text-xs leading-5 text-ink tabular-nums">
                {JSON.stringify(selectedEntry.metadata ?? {}, null, 2)}
              </pre>
            </div>
          </div>
        ) : null}
      </Sheet>
    </div>
  )
}
