import {
  Badge,
  Button,
  DataTable,
  PageHeader,
  PluginLink,
  RelativeTime,
  Sheet,
  StatePanel,
  Status,
  apiFetch,
  useLocale,
  type ActionRiskLevel,
  type DataTableColumn,
  type PluginPageProps,
  type StatusTone,
} from "@reliaforge/plugin-sdk"
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  Copy,
  Download,
  ExternalLink,
  RefreshCw,
  RotateCcw,
  Search,
  X,
} from "lucide-react"
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { copyTextToClipboard, countExportedRecords, resolveAuditResourceLink } from "./helpers"
import {
  FALLBACK_PLUGIN_IDS,
  formatAuditSummary,
  getAuditCopy,
  localizeActionLabel,
  localizePluginName,
} from "./i18n"
import type {
  AuditEntriesResponse,
  AuditEntry,
  AuditExportFormat,
  AuditFilters,
  AuditSummaryResponse,
  AuditTimeRange,
  ExportFeedback,
  PluginCatalogResponse,
  PluginDisplayNames,
} from "./types"

const PAGE_LIMIT = 50
const FILTER_DEBOUNCE_MS = 250
const COPY_FEEDBACK_MS = 1800
const EXPORT_FEEDBACK_MS = 6000
const TIME_RANGES: AuditTimeRange[] = ["all", "1h", "24h", "7d"]
const TIME_WINDOW_MS: Record<Exclude<AuditTimeRange, "all">, number> = {
  "1h": 3_600_000,
  "24h": 86_400_000,
  "7d": 7 * 86_400_000,
}
const EMPTY_FILTERS: AuditFilters = {
  plugin: "",
  actor: "",
  risk: "",
  status: "",
  q: "",
  timeRange: "all",
}

function riskTone(risk: ActionRiskLevel): StatusTone {
  if (risk === "safe") return "success"
  if (risk === "reversible") return "warning"
  return "danger"
}

function computeSinceIso(timeRange: AuditTimeRange): string | null {
  if (timeRange === "all") return null
  return new Date(Date.now() - TIME_WINDOW_MS[timeRange]).toISOString()
}

function buildFilterParams(filters: AuditFilters): URLSearchParams {
  const params = new URLSearchParams()
  if (filters.plugin.trim()) params.set("plugin", filters.plugin.trim())
  if (filters.actor.trim()) params.set("actor", filters.actor.trim())
  if (filters.risk) params.set("risk", filters.risk)
  if (filters.status) params.set("status", filters.status)
  if (filters.q.trim()) params.set("q", filters.q.trim())
  const sinceIso = computeSinceIso(filters.timeRange)
  if (sinceIso) params.set("since", sinceIso)
  return params
}

function buildEntriesPath(filters: AuditFilters, offset: number): string {
  const params = buildFilterParams(filters)
  params.set("limit", String(PAGE_LIMIT))
  params.set("offset", String(offset))
  return `/plugins/ops_audit/entries?${params.toString()}`
}

function buildExportUrl(filters: AuditFilters, format: AuditExportFormat): string {
  const params = buildFilterParams(filters)
  params.set("format", format)
  return `/api/v1/plugins/ops_audit/entries/export?${params.toString()}`
}

function readFiniteMetric(metadata: Record<string, unknown>, key: string): number | null {
  const raw = metadata[key]
  return typeof raw === "number" && Number.isFinite(raw) && raw >= 0 ? raw : null
}

function formatDurationSeconds(seconds: number): string {
  if (seconds < 60) {
    return Number.isInteger(seconds) ? `${seconds}s` : `${Number(seconds.toFixed(1))}s`
  }
  const rounded = Math.round(seconds)
  const hours = Math.floor(rounded / 3600)
  const minutes = Math.floor((rounded % 3600) / 60)
  const secs = rounded % 60
  if (hours > 0) {
    return secs > 0 ? `${hours}h ${minutes}m ${secs}s` : `${hours}h ${minutes}m`
  }
  return secs > 0 ? `${minutes}m ${secs}s` : `${minutes}m`
}

function formatByteCount(bytes: number): string {
  if (bytes < 1024) return `${Math.round(bytes)} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`
  if (bytes < 1024 ** 3) return `${(bytes / 1024 ** 2).toFixed(1)} MiB`
  return `${(bytes / 1024 ** 3).toFixed(2)} GiB`
}

function hasAnyFilter(filters: AuditFilters): boolean {
  return Boolean(
    filters.plugin.trim() ||
      filters.actor.trim() ||
      filters.q.trim() ||
      filters.risk ||
      filters.status ||
      filters.timeRange !== "all",
  )
}

export function AuditPage(_props: PluginPageProps) {
  const { locale } = useLocale()
  const copy = getAuditCopy(locale)

  const [summary, setSummary] = useState<AuditSummaryResponse | null>(null)
  const [entriesData, setEntriesData] = useState<AuditEntriesResponse | null>(null)
  const [installedPluginIds, setInstalledPluginIds] = useState<string[] | null>(null)
  const [pluginCatalog, setPluginCatalog] = useState<Record<string, PluginDisplayNames>>({})
  const [loading, setLoading] = useState(true)
  const [exporting, setExporting] = useState<AuditExportFormat | null>(null)
  const [exportFeedback, setExportFeedback] = useState<ExportFeedback | null>(null)
  const [error, setError] = useState<string | null>(null)

  const [draftActor, setDraftActor] = useState("")
  const [draftQuery, setDraftQuery] = useState("")
  const [filters, setFilters] = useState<AuditFilters>(EMPTY_FILTERS)
  const [offset, setOffset] = useState(0)

  const [selectedEntry, setSelectedEntry] = useState<AuditEntry | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [copiedField, setCopiedField] = useState<"id" | "json" | null>(null)

  const listRequestIdRef = useRef(0)
  const detailRequestIdRef = useRef(0)
  const copyTimerRef = useRef<number | null>(null)
  const exportTimerRef = useRef<number | null>(null)

  useEffect(() => {
    return () => {
      if (copyTimerRef.current !== null) window.clearTimeout(copyTimerRef.current)
      if (exportTimerRef.current !== null) window.clearTimeout(exportTimerRef.current)
    }
  }, [])

  useEffect(() => {
    let cancelled = false
    apiFetch<PluginCatalogResponse>("/api/v1/plugins")
      .then((payload) => {
        if (cancelled || !Array.isArray(payload?.plugins)) return
        const ids: string[] = []
        const catalog: Record<string, PluginDisplayNames> = {}
        for (const item of payload.plugins) {
          if (!item || typeof item.id !== "string" || !item.id.trim()) continue
          const id = item.id.trim()
          ids.push(id)
          const nav = item.frontend?.nav?.[0]
          catalog[id] = {
            en: item.name || nav?.label || id,
            zh: nav?.label_zh ?? undefined,
            uiMode: item.frontend?.ui_mode,
          }
        }
        setInstalledPluginIds(ids)
        setPluginCatalog(catalog)
      })
      .catch(() => {
        // Fallback silently to static known plugins + loaded audit entries when /api/v1/plugins is unavailable.
      })
    return () => {
      cancelled = true
    }
  }, [])

  const closeDetail = useCallback(() => {
    detailRequestIdRef.current += 1
    setSelectedEntry(null)
    setDetailLoading(false)
    setCopiedField(null)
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
    if (draftActor === filters.actor && draftQuery === filters.q) return
    const timer = window.setTimeout(() => {
      setOffset(0)
      setFilters((prev) => ({ ...prev, actor: draftActor, q: draftQuery }))
    }, FILTER_DEBOUNCE_MS)
    return () => window.clearTimeout(timer)
  }, [draftActor, draftQuery, filters.actor, filters.q])

  const inspectEntry = useCallback(async (entry: AuditEntry) => {
    const reqId = ++detailRequestIdRef.current
    setSelectedEntry(entry)
    setDetailLoading(true)
    setCopiedField(null)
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

  const handleCopy = useCallback(async (field: "id" | "json", text: string) => {
    const ok = await copyTextToClipboard(text)
    if (!ok) return
    setCopiedField(field)
    if (copyTimerRef.current !== null) {
      window.clearTimeout(copyTimerRef.current)
    }
    copyTimerRef.current = window.setTimeout(() => {
      setCopiedField(null)
      copyTimerRef.current = null
    }, COPY_FEEDBACK_MS)
  }, [])

  const handleExport = useCallback(
    async (format: AuditExportFormat) => {
      const effectiveFilters: AuditFilters = {
        ...filters,
        actor: draftActor,
        q: draftQuery,
      }
      const url = buildExportUrl(effectiveFilters, format)
      setExporting(format)
      setError(null)
      setExportFeedback(null)
      try {
        const response = await fetch(url, {
          method: "GET",
          credentials: "same-origin",
          headers: {
            Accept: format === "csv" ? "text/csv" : "application/x-ndjson",
          },
        })
        if (!response.ok) {
          throw new Error(`${copy.exportFailed} (HTTP ${response.status})`)
        }
        const text = await response.text()
        const count = countExportedRecords(text, format)
        const blob = new Blob([text], {
          type: format === "csv" ? "text/csv;charset=utf-8" : "application/x-ndjson;charset=utf-8",
        })
        const objectUrl = URL.createObjectURL(blob)
        try {
          const link = document.createElement("a")
          link.href = objectUrl
          link.download = `reliaforge-ops-audit.${format}`
          link.style.display = "none"
          document.body.appendChild(link)
          link.click()
          document.body.removeChild(link)
        } finally {
          URL.revokeObjectURL(objectUrl)
        }
        setExportFeedback({
          format,
          count,
          filtered: hasAnyFilter(effectiveFilters),
        })
        if (exportTimerRef.current !== null) {
          window.clearTimeout(exportTimerRef.current)
        }
        exportTimerRef.current = window.setTimeout(() => {
          setExportFeedback(null)
          exportTimerRef.current = null
        }, EXPORT_FEEDBACK_MS)
      } catch (err) {
        setError(err instanceof Error ? err.message : copy.exportFailed)
      } finally {
        setExporting(null)
      }
    },
    [copy.exportFailed, draftActor, draftQuery, filters],
  )

  const pluginOptions = useMemo(() => {
    const base =
      installedPluginIds !== null && installedPluginIds.length > 0
        ? ["platform", ...installedPluginIds]
        : [...FALLBACK_PLUGIN_IDS]
    const dynamic = (entriesData?.entries ?? []).map((item) => item.plugin_id)
    return Array.from(new Set([...base, ...dynamic])).sort()
  }, [entriesData, installedPluginIds])

  const hasActiveFilters = Boolean(
    hasAnyFilter(filters) || draftActor.trim() || draftQuery.trim(),
  )

  const handleResetFilters = useCallback(() => {
    setDraftActor("")
    setDraftQuery("")
    setOffset(0)
    setFilters(EMPTY_FILTERS)
  }, [])

  const columns = useMemo<DataTableColumn<AuditEntry>[]>(
    () => [
      {
        id: "occurred_at",
        header: copy.colTime,
        nowrap: true,
        numeric: true,
        className: "px-2 sm:px-3",
        accessor: (row) => row.occurred_at,
        cell: (row) => <RelativeTime value={row.occurred_at} className="text-xs text-muted" />,
      },
      {
        id: "plugin_id",
        header: copy.colPlugin,
        nowrap: true,
        hideBelow: "sm",
        accessor: (row) => localizePluginName(row.plugin_id, locale, pluginCatalog),
        cell: (row) => (
          <Badge tone="neutral" title={row.plugin_id}>
            {localizePluginName(row.plugin_id, locale, pluginCatalog)}
          </Badge>
        ),
      },
      {
        id: "action_id",
        header: copy.colAction,
        className: "px-2 sm:px-3",
        accessor: (row) => `${localizeActionLabel(row.action_id, locale)} ${row.action_id}`,
        cell: (row) => {
          const actionLabel = localizeActionLabel(row.action_id, locale)
          const pluginName = localizePluginName(row.plugin_id, locale, pluginCatalog)
          return (
            <div className="min-w-0 max-w-[9.5rem] sm:max-w-[13rem]">
              <div className="truncate text-xs font-medium text-ink" title={actionLabel}>
                {actionLabel}
              </div>
              <div className="mt-0.5 flex items-center gap-1 truncate text-[11px] text-muted">
                <span className="shrink-0 sm:hidden">{pluginName} ·</span>
                <span className="truncate font-mono" title={row.action_id}>
                  {row.action_id}
                </span>
              </div>
            </div>
          )
        },
      },
      {
        id: "summary",
        header: copy.colSummary,
        minWidth: "13rem",
        hideBelow: "md",
        accessor: (row) => `${formatAuditSummary(row.summary, locale)} ${row.summary}`,
        cell: (row) => {
          const localized = formatAuditSummary(row.summary, locale)
          return (
            <div className="max-w-[22rem] truncate text-xs text-ink" title={localized}>
              {localized}
            </div>
          )
        },
      },
      {
        id: "target",
        header: copy.colTarget,
        minWidth: "9rem",
        truncate: true,
        hideBelow: "lg",
        accessor: (row) => row.target,
        cell: (row) => <span className="font-mono text-xs text-ink">{row.target}</span>,
      },
      {
        id: "actor",
        header: copy.colActor,
        width: "7rem",
        nowrap: true,
        hideBelow: "xl",
        accessor: (row) => row.actor,
        cell: (row) => <span className="text-xs text-ink">{row.actor}</span>,
      },
      {
        id: "risk",
        header: copy.colRisk,
        nowrap: true,
        className: "px-2 sm:px-3",
        accessor: (row) => row.risk,
        cell: (row) => (
          <Status value={row.risk} tone={riskTone(row.risk)} label={copy.riskLabels[row.risk]} />
        ),
      },
      {
        id: "status",
        header: copy.colStatus,
        nowrap: true,
        className: "px-2 sm:px-3",
        accessor: (row) => row.status,
        cell: (row) => <Status value={row.status} />,
      },
    ],
    [copy, locale, pluginCatalog],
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

  const selectedMeta = selectedEntry?.metadata ?? {}
  const sessionDuration = readFiniteMetric(selectedMeta, "duration_seconds")
  const sessionBytesIn = readFiniteMetric(selectedMeta, "bytes_in")
  const sessionBytesOut = readFiniteMetric(selectedMeta, "bytes_out")
  const hasSessionMetrics =
    sessionDuration !== null || sessionBytesIn !== null || sessionBytesOut !== null
  const resourceLink = selectedEntry
    ? resolveAuditResourceLink(selectedEntry, pluginCatalog)
    : null

  const exportBannerText = exportFeedback
    ? (exportFeedback.filtered ? copy.exportSuccessFiltered : copy.exportSuccessAll)
        .replace("{format}", exportFeedback.format.toUpperCase())
        .replace("{count}", String(exportFeedback.count))
        .replace("{unit}", exportFeedback.count === 1 ? copy.entrySingular : copy.entryPlural)
    : null

  const filterToolbar = (
    <div
      className="flex w-full flex-col gap-1.5 sm:flex-row sm:flex-wrap sm:items-center"
      data-testid="audit-filter-toolbar"
    >
      <div className="relative flex w-full items-center sm:w-52">
        <Search className="pointer-events-none absolute left-2 h-3 w-3 text-muted" aria-hidden="true" />
        <input
          type="text"
          aria-label={copy.filterQuery}
          value={draftQuery}
          onChange={(event) => setDraftQuery(event.target.value)}
          placeholder={copy.filterQueryPlaceholder}
          className="h-7 w-full rounded-md border border-line bg-panel pl-6 pr-6 text-xs text-ink placeholder:text-muted focus:border-accent focus:outline-none"
        />
        {draftQuery ? (
          <button
            type="button"
            aria-label={copy.clearSearch}
            onClick={() => setDraftQuery("")}
            className="absolute right-1.5 inline-flex h-4 w-4 items-center justify-center rounded text-muted hover:text-ink"
          >
            <X className="h-3 w-3" aria-hidden="true" />
          </button>
        ) : null}
      </div>

      <div className="flex items-center gap-1.5 sm:contents">
        <div
          role="group"
          aria-label={copy.filterTimeRange}
          className="inline-flex h-7 shrink-0 items-center rounded-md border border-line bg-panel p-0.5"
        >
          {TIME_RANGES.map((range) => {
            const active = filters.timeRange === range
            return (
              <button
                key={range}
                type="button"
                aria-pressed={active}
                onClick={() => {
                  setOffset(0)
                  setFilters((prev) => ({ ...prev, timeRange: range }))
                }}
                className={`h-6 rounded px-2 text-[11px] font-medium tabular-nums transition-colors ${
                  active
                    ? "bg-accent-soft text-accent"
                    : "text-muted hover:text-ink"
                }`}
              >
                {copy.timeRangeLabels[range]}
              </button>
            )
          })}
        </div>

        <input
          type="text"
          aria-label={copy.filterActor}
          value={draftActor}
          onChange={(event) => setDraftActor(event.target.value)}
          placeholder={copy.filterActorPlaceholder}
          className="h-7 min-w-0 flex-1 rounded-md border border-line bg-panel px-2 text-xs text-ink placeholder:text-muted focus:border-accent focus:outline-none sm:w-28 sm:flex-none"
        />
      </div>

      <div className="flex flex-wrap items-center gap-1.5 sm:contents">
        <select
          aria-label={copy.filterPlugin}
          value={filters.plugin}
          onChange={(event) => {
            setOffset(0)
            setFilters((prev) => ({ ...prev, plugin: event.target.value }))
          }}
          className="h-7 min-w-0 flex-1 rounded-md border border-line bg-panel px-2 text-xs text-ink focus:border-accent focus:outline-none sm:w-auto sm:flex-none"
        >
          <option value="">{copy.allPlugins}</option>
          {pluginOptions.map((item) => (
            <option key={item} value={item}>
              {localizePluginName(item, locale, pluginCatalog)}
            </option>
          ))}
        </select>

        <select
          aria-label={copy.filterRisk}
          value={filters.risk}
          onChange={(event) => {
            setOffset(0)
            setFilters((prev) => ({ ...prev, risk: event.target.value }))
          }}
          className="h-7 min-w-0 flex-1 rounded-md border border-line bg-panel px-2 text-xs text-ink focus:border-accent focus:outline-none sm:w-auto sm:flex-none"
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
          className="h-7 min-w-0 flex-1 rounded-md border border-line bg-panel px-2 text-xs text-ink focus:border-accent focus:outline-none sm:w-auto sm:flex-none"
        >
          <option value="">{copy.allStatuses}</option>
          <option value="succeeded">{copy.statusLabels.succeeded}</option>
          <option value="failed">{copy.statusLabels.failed}</option>
          <option value="blocked">{copy.statusLabels.blocked}</option>
        </select>

        {hasActiveFilters ? (
          <Button
            type="button"
            variant="ghost"
            size="small"
            onClick={handleResetFilters}
            className="h-7 shrink-0 px-2 text-xs"
          >
            <RotateCcw className="h-3 w-3" aria-hidden="true" />
            {copy.resetFilters}
          </Button>
        ) : null}
      </div>
    </div>
  )

  return (
    <div data-rf-plugin="ops_audit" className="space-y-4">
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
              <span className="text-muted/50" aria-hidden="true">·</span>
              <span className="text-muted">
                {copy.metaTotal.replace("{count}", String(summary.total_entries))}
              </span>
              {summary.webhook_enabled ? (
                <>
                  <span className="text-muted/50" aria-hidden="true">·</span>
                  <Badge tone="info" data-testid="audit-webhook-indicator">
                    {copy.metaWebhookActive}
                  </Badge>
                </>
              ) : null}
            </div>
          ) : undefined
        }
        actions={
          <div className="flex items-center gap-1.5">
            <Button
              type="button"
              variant="secondary"
              size="small"
              aria-label={copy.exportJsonl}
              title={copy.exportJsonl}
              disabled={exporting !== null}
              onClick={() => void handleExport("jsonl")}
              className="h-8 gap-1 px-2.5 text-xs"
            >
              <Download className="h-3.5 w-3.5" aria-hidden="true" />
              JSONL
            </Button>
            <Button
              type="button"
              variant="secondary"
              size="small"
              aria-label={copy.exportCsv}
              title={copy.exportCsv}
              disabled={exporting !== null}
              onClick={() => void handleExport("csv")}
              className="h-8 gap-1 px-2.5 text-xs"
            >
              <Download className="h-3.5 w-3.5" aria-hidden="true" />
              CSV
            </Button>
            <Button
              variant="secondary"
              size="small"
              aria-label={copy.refresh}
              title={copy.refresh}
              disabled={loading}
              onClick={() => void loadAudit()}
              className="h-8 w-8 p-0"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} aria-hidden="true" />
            </Button>
          </div>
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

      {exportBannerText ? (
        <div
          role="status"
          data-testid="audit-export-feedback"
          className="flex items-center justify-between gap-2 rounded-lg border border-success/30 bg-success-soft px-3.5 py-2 text-xs text-success-ink"
        >
          <div className="flex items-center gap-2">
            <CheckCircle2 className="h-4 w-4 shrink-0" aria-hidden="true" />
            <span>{exportBannerText}</span>
          </div>
          <button
            type="button"
            aria-label={copy.dismiss}
            onClick={() => setExportFeedback(null)}
            className="inline-flex h-5 w-5 items-center justify-center rounded opacity-75 hover:opacity-100"
          >
            <X className="h-3.5 w-3.5" aria-hidden="true" />
          </button>
        </div>
      ) : null}

      {error ? (
        <div role="alert" className="rounded-lg border border-danger/25 bg-danger-soft px-3.5 py-2.5 text-xs text-danger-ink">
          {error}
        </div>
      ) : null}

      <DataTable
        columns={columns}
        rows={entries}
        rowKey={(row) => row.id}
        density="compact"
        searchable={false}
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
            <div className="flex flex-wrap items-center gap-2">
              <Button
                type="button"
                variant="secondary"
                size="small"
                data-testid="audit-copy-id"
                onClick={() => void handleCopy("id", selectedEntry.id)}
                className="h-8 gap-1.5 px-2.5 text-xs"
              >
                {copiedField === "id" ? (
                  <Check className="h-3.5 w-3.5 text-success-ink" aria-hidden="true" />
                ) : (
                  <Copy className="h-3.5 w-3.5" aria-hidden="true" />
                )}
                <span>{copiedField === "id" ? copy.copied : copy.copyAuditId}</span>
              </Button>
              <Button
                type="button"
                variant="secondary"
                size="small"
                data-testid="audit-copy-json"
                onClick={() => void handleCopy("json", JSON.stringify(selectedEntry, null, 2))}
                className="h-8 gap-1.5 px-2.5 text-xs"
              >
                {copiedField === "json" ? (
                  <Check className="h-3.5 w-3.5 text-success-ink" aria-hidden="true" />
                ) : (
                  <Copy className="h-3.5 w-3.5" aria-hidden="true" />
                )}
                <span>{copiedField === "json" ? copy.copied : copy.copyJson}</span>
              </Button>
              {resourceLink ? (
                <PluginLink
                  pluginId={resourceLink.pluginId}
                  to={resourceLink.to}
                  data-testid="audit-resource-link"
                  className="inline-flex h-8 items-center gap-1.5 rounded-md border border-line bg-panel px-2.5 text-xs font-medium text-ink transition-colors hover:border-accent/50 hover:bg-panel-inset hover:text-accent"
                >
                  <span>
                    {(resourceLink.kind === "resource" ? copy.openInPlugin : copy.openPluginWorkspace)
                      .replace("{plugin}", localizePluginName(resourceLink.pluginId, locale, pluginCatalog))}
                  </span>
                  <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
                </PluginLink>
              ) : null}
            </div>

            {detailLoading ? <p className="text-xs text-muted">{copy.detailLoading}</p> : null}

            <div className="grid gap-3 sm:grid-cols-2">
              <div className="rounded-md border border-line bg-panel-inset p-3">
                <p className="text-[11px] text-muted">{copy.colPlugin}</p>
                <p className="mt-1 text-xs font-medium text-ink">
                  {localizePluginName(selectedEntry.plugin_id, locale, pluginCatalog)}
                </p>
                <p className="mt-0.5 font-mono text-[11px] text-muted">{selectedEntry.plugin_id}</p>
              </div>
              <div className="rounded-md border border-line bg-panel-inset p-3">
                <p className="text-[11px] text-muted">{copy.colAction}</p>
                <p className="mt-1 text-xs font-medium text-ink">
                  {localizeActionLabel(selectedEntry.action_id, locale)}
                </p>
                <p className="mt-0.5 font-mono text-[11px] text-muted">{selectedEntry.action_id}</p>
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
            {hasSessionMetrics ? (
              <div data-testid="audit-session-metrics" className="space-y-2">
                <p className="text-xs font-medium text-muted">{copy.detailSessionMetrics}</p>
                <div className="grid gap-3 sm:grid-cols-3">
                  {sessionDuration !== null ? (
                    <div className="rounded-md border border-line bg-panel-inset p-3">
                      <p className="text-[11px] text-muted">{copy.detailDuration}</p>
                      <p className="mt-1 font-mono text-xs font-medium tabular-nums text-ink">
                        {formatDurationSeconds(sessionDuration)}
                      </p>
                    </div>
                  ) : null}
                  {sessionBytesIn !== null ? (
                    <div className="rounded-md border border-line bg-panel-inset p-3">
                      <p className="text-[11px] text-muted">{copy.detailBytesIn}</p>
                      <p className="mt-1 font-mono text-xs font-medium tabular-nums text-ink">
                        {formatByteCount(sessionBytesIn)}
                      </p>
                    </div>
                  ) : null}
                  {sessionBytesOut !== null ? (
                    <div className="rounded-md border border-line bg-panel-inset p-3">
                      <p className="text-[11px] text-muted">{copy.detailBytesOut}</p>
                      <p className="mt-1 font-mono text-xs font-medium tabular-nums text-ink">
                        {formatByteCount(sessionBytesOut)}
                      </p>
                    </div>
                  ) : null}
                </div>
              </div>
            ) : null}
            <div>
              <p className="text-xs font-medium text-muted">{copy.detailSummary}</p>
              <p className="mt-1 text-sm text-ink">{formatAuditSummary(selectedEntry.summary, locale)}</p>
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
