import {
  Badge,
  Button,
  ConfirmActionDialog,
  DataTable,
  LogViewer,
  PageHeader,
  RelativeTime,
  RowActions,
  Sheet,
  Sparkline,
  StatGrid,
  StatTile,
  StatePanel,
  Status,
  apiFetch,
  useLocale,
  type ConfirmActionRequest,
  type DataTableColumn,
  type LogLine,
  type PluginPageProps,
  type SparklineColor,
  type StatTileProps,
  type StatusTone,
} from "@reliaforge/plugin-sdk"
import { BellOff, ExternalLink, FileSearch, LineChart, Plus, RefreshCw, Trash2 } from "lucide-react"
import { Fragment, useCallback, useEffect, useMemo, useState } from "react"
import { getObservabilityCopy } from "./i18n"
import type {
  ActionExecuteResponse,
  ActionPreviewResponse,
  AlertItem,
  AlertsResponse,
  BackendHealth,
  LogLabelValuesResponse,
  LogLabelsResponse,
  LogQueryResponse,
  MetricCard,
  MetricsSummaryResponse,
  ObservabilityStatusResponse,
  SilenceItem,
  SilenceMatcher,
} from "./types"

type ObsTab = "logs" | "metrics" | "alerts"

function isMetaAlert(alert: AlertItem): boolean {
  return (
    Boolean(alert.is_meta)
    || alert.alertname === "Watchdog"
    || alert.alertname === "InfoInhibitor"
    || alert.severity.trim().toLowerCase() === "none"
  )
}

function connectorDotClass(health: BackendHealth): string {
  if (!health.configured) return "bg-muted/50"
  return health.healthy ? "bg-success" : "bg-danger"
}

const METRIC_LABELS_ZH: Record<string, string> = {
  node_cpu: "节点 CPU",
  node_memory: "节点内存",
  pod_restarts: "Pod 重启 (1h)",
  http_error_ratio: "HTTP 5xx 比率",
  "Node CPU": "节点 CPU",
  "Node Memory": "节点内存",
  "Pod Restarts (1h)": "Pod 重启 (1h)",
  "HTTP 5xx Ratio": "HTTP 5xx 比率",
}

function localizeMetricLabel(card: MetricCard, locale: "en" | "zh"): string {
  if (locale !== "zh") return card.label
  return METRIC_LABELS_ZH[card.id] ?? METRIC_LABELS_ZH[card.label] ?? card.label
}

function metricTileTone(tone: string): NonNullable<StatTileProps["tone"]> {
  if (tone === "danger" || tone === "critical") return "danger"
  if (tone === "warning") return "warning"
  return "default"
}

function metricSparklineColor(tone: string): SparklineColor {
  if (tone === "danger" || tone === "critical") return "danger"
  if (tone === "warning") return "warning"
  return "accent"
}

function resolveSeverityStatus(
  severity: string,
  copy: ReturnType<typeof getObservabilityCopy>,
): { tone?: StatusTone; label?: string } {
  const norm = severity.trim().toLowerCase()
  if (norm === "critical") return { tone: "danger", label: copy.sevCritical }
  if (norm === "error") return { tone: "danger" }
  if (norm === "warning") return { tone: "warning" }
  if (norm === "info") return { tone: "info", label: copy.sevInfo }
  if (norm === "none") return { tone: "neutral", label: copy.sevNone }
  return { tone: "neutral" }
}

function resolveSilenceStatus(
  state: string,
  copy: ReturnType<typeof getObservabilityCopy>,
): { tone: StatusTone; label: string } {
  const norm = state.trim().toLowerCase()
  if (norm === "active") return { tone: "info", label: copy.silenceActive }
  if (norm === "pending") return { tone: "warning", label: copy.silencePending }
  return { tone: "neutral", label: copy.silenceExpired }
}

function formatSeriesRange(card: MetricCard, minLabel: string, maxLabel: string): string | undefined {
  if (card.series.length === 0) return undefined
  const values = card.series.map((p) => p.value)
  return `${minLabel} ${Math.min(...values).toFixed(1)} · ${maxLabel} ${Math.max(...values).toFixed(1)}`
}

interface PendingActionState {
  title: string
  executePath: string
  preview: ActionPreviewResponse
}

export function ObservabilityPage(_props: PluginPageProps) {
  const { locale } = useLocale()
  const copy = getObservabilityCopy(locale)

  const [tab, setTab] = useState<ObsTab>("logs")
  const [status, setStatus] = useState<ObservabilityStatusResponse | null>(null)
  const [statusLoading, setStatusLoading] = useState(true)
  const [statusError, setStatusError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  const [labelValues, setLabelValues] = useState<Record<string, string[]>>({
    namespace: [],
    app: [],
    pod: [],
  })
  const [namespaceFilter, setNamespaceFilter] = useState("")
  const [appFilter, setAppFilter] = useState("")
  const [podFilter, setPodFilter] = useState("")
  const [levelFilter, setLevelFilter] = useState("")
  const [rangeFilter, setRangeFilter] = useState("1h")
  const [limitFilter, setLimitFilter] = useState("200")
  const [searchFilter, setSearchFilter] = useState("")
  const [logResult, setLogResult] = useState<LogQueryResponse | null>(null)
  const [logsLoading, setLogsLoading] = useState(false)
  const [logsError, setLogsError] = useState<string | null>(null)

  const [metrics, setMetrics] = useState<MetricsSummaryResponse | null>(null)
  const [metricsLoading, setMetricsLoading] = useState(false)
  const [metricsError, setMetricsError] = useState<string | null>(null)

  const [alertsData, setAlertsData] = useState<AlertsResponse | null>(null)
  const [alertsLoading, setAlertsLoading] = useState(false)
  const [alertsError, setAlertsError] = useState<string | null>(null)
  const [showMetaAlerts, setShowMetaAlerts] = useState(false)

  const [silenceSheetOpen, setSilenceSheetOpen] = useState(false)
  const [matchers, setMatchers] = useState<SilenceMatcher[]>([
    { name: "alertname", value: "", is_regex: false },
  ])
  const [durationMinutes, setDurationMinutes] = useState(60)
  const [comment, setComment] = useState("")
  const [formError, setFormError] = useState<string | null>(null)

  const [pendingAction, setPendingAction] = useState<PendingActionState | null>(null)
  const [actionExecuting, setActionExecuting] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)

  const loadLokiLabels = useCallback(async () => {
    try {
      const labelsRes = await apiFetch<LogLabelsResponse>("/plugins/observability/logs/labels")
      const targets = ["namespace", "app", "pod"].filter((l) => labelsRes.labels.includes(l))
      if (targets.length === 0) return
      const entries = await Promise.all(
        targets.map(async (labelName) => {
          const valRes = await apiFetch<LogLabelValuesResponse>(
            `/plugins/observability/logs/label/${encodeURIComponent(labelName)}/values`,
          )
          return [labelName, valRes.values] as const
        }),
      )
      setLabelValues((prev) => {
        const next = { ...prev }
        for (const [k, v] of entries) next[k] = v
        return next
      })
    } catch {
      // Label autocomplete is non-blocking.
    }
  }, [])

  const runLogQuery = useCallback(async () => {
    setLogsLoading(true)
    setLogsError(null)
    try {
      const params = new URLSearchParams()
      if (namespaceFilter) params.set("namespace", namespaceFilter)
      if (appFilter) params.set("app", appFilter)
      if (podFilter) params.set("pod", podFilter)
      if (levelFilter) params.set("level", levelFilter)
      if (searchFilter.trim()) params.set("search", searchFilter.trim())
      params.set("range", rangeFilter)
      params.set("limit", limitFilter)
      params.set("direction", "backward")
      const payload = await apiFetch<LogQueryResponse>(
        `/plugins/observability/logs/query?${params.toString()}`,
      )
      setLogResult(payload)
    } catch (err) {
      setLogsError(err instanceof Error ? err.message : copy.errorFallback)
    } finally {
      setLogsLoading(false)
    }
  }, [appFilter, copy.errorFallback, levelFilter, limitFilter, namespaceFilter, podFilter, rangeFilter, searchFilter])

  const loadMetrics = useCallback(async () => {
    setMetricsLoading(true)
    setMetricsError(null)
    try {
      const payload = await apiFetch<MetricsSummaryResponse>("/plugins/observability/metrics/summary")
      setMetrics(payload)
    } catch (err) {
      setMetricsError(err instanceof Error ? err.message : copy.errorFallback)
    } finally {
      setMetricsLoading(false)
    }
  }, [copy.errorFallback])

  const loadAlerts = useCallback(async () => {
    setAlertsLoading(true)
    setAlertsError(null)
    try {
      const payload = await apiFetch<AlertsResponse>("/plugins/observability/alerts")
      setAlertsData(payload)
    } catch (err) {
      setAlertsError(err instanceof Error ? err.message : copy.errorFallback)
    } finally {
      setAlertsLoading(false)
    }
  }, [copy.errorFallback])

  const loadStatus = useCallback(async (bootstrapTabs = true) => {
    setStatusLoading(true)
    setStatusError(null)
    try {
      const payload = await apiFetch<ObservabilityStatusResponse>("/plugins/observability/status")
      setStatus(payload)
      if (bootstrapTabs) {
        if (payload.loki.configured) {
          void loadLokiLabels()
          void runLogQuery()
        }
        if (payload.prometheus.configured) {
          void loadMetrics()
        }
        if (payload.alertmanager.configured) {
          void loadAlerts()
        }
      }
      return payload
    } catch (err) {
      setStatusError(err instanceof Error ? err.message : copy.errorFallback)
      return null
    } finally {
      setStatusLoading(false)
    }
  }, [copy.errorFallback, loadAlerts, loadLokiLabels, loadMetrics, runLogQuery])

  useEffect(() => {
    void loadStatus(true)
    // Initial status bootstrap only.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const handleRefreshTab = useCallback(async () => {
    const latest = await loadStatus(false)
    const activeStatus = latest ?? status
    if (tab === "logs" && activeStatus?.loki.configured) {
      void loadLokiLabels()
      void runLogQuery()
    } else if (tab === "metrics" && activeStatus?.prometheus.configured) {
      void loadMetrics()
    } else if (tab === "alerts" && activeStatus?.alertmanager.configured) {
      void loadAlerts()
    }
  }, [loadAlerts, loadLokiLabels, loadMetrics, loadStatus, runLogQuery, status, tab])

  const openBlankSilenceSheet = useCallback(() => {
    setMatchers([{ name: "alertname", value: "", is_regex: false }])
    setDurationMinutes(60)
    setComment("")
    setFormError(null)
    setSilenceSheetOpen(true)
  }, [])

  const openSilenceFromAlert = useCallback((alert: AlertItem) => {
    const nextMatchers: SilenceMatcher[] = [
      { name: "alertname", value: alert.alertname, is_regex: false },
    ]
    if (alert.namespace) {
      nextMatchers.push({ name: "namespace", value: alert.namespace, is_regex: false })
    }
    setMatchers(nextMatchers)
    setDurationMinutes(60)
    setComment(`Silence ${alert.alertname}`)
    setFormError(null)
    setSilenceSheetOpen(true)
  }, [])

  const previewCreateSilence = useCallback(async () => {
    const hasIncompleteRow = matchers.some((m) => {
      const hasName = m.name.trim().length > 0
      const hasValue = m.value.trim().length > 0
      return hasName !== hasValue
    })
    if (hasIncompleteRow) {
      setFormError(copy.validationIncompleteMatcher)
      return
    }
    const cleaned = matchers.filter((m) => m.name.trim().length > 0 && m.value.trim().length > 0)
    if (cleaned.length === 0) {
      setFormError(copy.validationNeedMatcher)
      return
    }
    setFormError(null)
    setActionError(null)
    try {
      const preview = await apiFetch<ActionPreviewResponse>("/plugins/observability/silences/preview", {
        method: "POST",
        body: {
          matchers: cleaned.map((m) => ({
            name: m.name.trim(),
            value: m.value.trim(),
            is_regex: m.is_regex,
          })),
          duration_minutes: Math.max(1, Number(durationMinutes) || 60),
          comment: comment.trim() || "Maintenance silence",
        },
      })
      setPendingAction({
        title: copy.confirmSilenceTitle,
        executePath: "/plugins/observability/silences/execute",
        preview,
      })
    } catch (err) {
      setFormError(err instanceof Error ? err.message : copy.errorFallback)
    }
  }, [
    comment,
    copy.confirmSilenceTitle,
    copy.errorFallback,
    copy.validationIncompleteMatcher,
    copy.validationNeedMatcher,
    durationMinutes,
    matchers,
  ])

  const previewExpireSilence = useCallback(
    async (silenceId: string) => {
      setAlertsError(null)
      setActionError(null)
      try {
        const preview = await apiFetch<ActionPreviewResponse>(
          `/plugins/observability/silences/${encodeURIComponent(silenceId)}/expire/preview`,
          { method: "POST" },
        )
        setPendingAction({
          title: copy.confirmExpireTitle,
          executePath: `/plugins/observability/silences/${encodeURIComponent(silenceId)}/expire/execute`,
          preview,
        })
      } catch (err) {
        setAlertsError(err instanceof Error ? err.message : copy.errorFallback)
      }
    },
    [copy.confirmExpireTitle, copy.errorFallback],
  )

  const handleConfirmAction = useCallback(async () => {
    if (!pendingAction) return
    setActionExecuting(true)
    setActionError(null)
    try {
      const result = await apiFetch<ActionExecuteResponse>(pendingAction.executePath, {
        method: "POST",
        body: { token: pendingAction.preview.token },
      })
      if (result.status !== "succeeded") {
        setPendingAction(null)
        setActionError(null)
        setAlertsError(`${result.message || result.status} (${copy.auditRecorded}: ${result.audit_id})`)
        return
      }
      setPendingAction(null)
      setSilenceSheetOpen(false)
      setNotice(`${result.message} (${copy.auditRecorded}: ${result.audit_id})`)
      await loadAlerts()
    } catch (err) {
      setPendingAction(null)
      setActionError(null)
      setAlertsError(err instanceof Error ? err.message : "Operation failed")
    } finally {
      setActionExecuting(false)
    }
  }, [copy.auditRecorded, loadAlerts, pendingAction])

  const logLines = useMemo<LogLine[]>(() => {
    if (!logResult) return []
    return logResult.entries.map((entry, idx) => ({
      id: `${entry.timestamp}-${idx}`,
      timestamp: entry.timestamp,
      level: entry.labels?.level || entry.labels?.severity,
      source: entry.labels?.pod || entry.labels?.app || entry.labels?.namespace,
      message: entry.line,
    }))
  }, [logResult])

  const allAlerts = useMemo(() => alertsData?.alerts ?? [], [alertsData])
  const metaCount = useMemo(
    () => alertsData?.meta_count ?? allAlerts.filter(isMetaAlert).length,
    [alertsData?.meta_count, allAlerts],
  )
  const visibleAlerts = useMemo(
    () => (showMetaAlerts ? allAlerts : allAlerts.filter((a) => !isMetaAlert(a))),
    [allAlerts, showMetaAlerts],
  )
  const firingCount = useMemo(
    () => alertsData?.firing_count ?? allAlerts.filter((a) => !isMetaAlert(a) && a.state === "active").length,
    [alertsData?.firing_count, allAlerts],
  )

  const alertColumns = useMemo<DataTableColumn<AlertItem>[]>(
    () => [
      {
        id: "alertname",
        header: copy.colAlertName,
        minWidth: "11rem",
        truncate: true,
        accessor: (row) => row.alertname,
        cell: (row) => (
          <div className="flex items-center gap-1.5 min-w-0">
            <span className="truncate font-medium text-ink">{row.alertname}</span>
            {isMetaAlert(row) ? <Badge tone="neutral">{copy.systemTag}</Badge> : null}
          </div>
        ),
      },
      {
        id: "severity",
        header: copy.colSeverity,
        width: "6.5rem",
        nowrap: true,
        accessor: (row) => row.severity,
        cell: (row) => {
          const resolved = resolveSeverityStatus(row.severity, copy)
          return <Status value={row.severity} tone={resolved.tone} label={resolved.label} />
        },
      },
      {
        id: "namespace",
        header: copy.colNamespace,
        width: "8rem",
        nowrap: true,
        hideBelow: "md",
        accessor: (row) => row.namespace,
        cell: (row) => <span className="font-mono text-xs text-muted">{row.namespace || "cluster"}</span>,
      },
      {
        id: "state",
        header: copy.colState,
        width: "6.5rem",
        nowrap: true,
        accessor: (row) => row.state,
        cell: (row) => <Status value={row.state} tone={isMetaAlert(row) ? "neutral" : undefined} />,
      },
      {
        id: "summary",
        header: copy.colSummary,
        minWidth: "13rem",
        truncate: true,
        hideBelow: "lg",
        accessor: (row) => row.summary,
        cell: (row) => <span className="text-xs text-muted">{row.summary || "—"}</span>,
      },
      {
        id: "starts_at",
        header: copy.colStartsAt,
        width: "7rem",
        nowrap: true,
        numeric: true,
        hideBelow: "sm",
        accessor: (row) => row.starts_at,
        cell: (row) => <RelativeTime value={row.starts_at} className="text-xs text-muted" />,
      },
      {
        id: "actions",
        header: copy.colActions,
        width: "4rem",
        align: "right",
        nowrap: true,
        sticky: "right",
        cell: (row) => (
          <RowActions
            inline={[
              {
                id: "silence",
                label: copy.silenceAction,
                icon: <BellOff className="h-3.5 w-3.5" aria-hidden="true" />,
                disabled: Boolean(alertsData?.read_only),
                onClick: () => openSilenceFromAlert(row),
              },
            ]}
          />
        ),
      },
    ],
    [alertsData?.read_only, copy, openSilenceFromAlert],
  )

  const silenceColumns = useMemo<DataTableColumn<SilenceItem>[]>(
    () => [
      {
        id: "matchers",
        header: copy.colMatchers,
        minWidth: "12rem",
        accessor: (row) => row.matchers.map((m) => `${m.name}=${m.value}`).join(", "),
        cell: (row) => (
          <div className="flex flex-wrap gap-1">
            {row.matchers.map((m, idx) => (
              <span
                key={`${m.name}-${idx}`}
                className="rounded border border-line bg-panel-inset px-1.5 py-0.5 font-mono text-[11px] text-ink whitespace-nowrap"
              >
                {m.name}
                {m.is_regex ? "=~" : "="}
                {m.value}
              </span>
            ))}
          </div>
        ),
      },
      {
        id: "created_by",
        header: copy.colCreatedBy,
        width: "7.5rem",
        nowrap: true,
        hideBelow: "md",
        accessor: (row) => row.created_by,
        cell: (row) => <span className="text-xs text-ink">{row.created_by}</span>,
      },
      {
        id: "comment",
        header: copy.colComment,
        minWidth: "10rem",
        truncate: true,
        hideBelow: "lg",
        accessor: (row) => row.comment,
        cell: (row) => <span className="text-xs text-muted">{row.comment || "—"}</span>,
      },
      {
        id: "ends_at",
        header: copy.colEndsAt,
        width: "7rem",
        nowrap: true,
        numeric: true,
        accessor: (row) => row.ends_at,
        cell: (row) => <RelativeTime value={row.ends_at} className="text-xs text-muted" />,
      },
      {
        id: "state",
        header: copy.colState,
        width: "6.5rem",
        nowrap: true,
        accessor: (row) => row.state,
        cell: (row) => {
          const resolved = resolveSilenceStatus(row.state, copy)
          return <Status value={row.state} tone={resolved.tone} label={resolved.label} />
        },
      },
      {
        id: "actions",
        header: copy.colActions,
        width: "4rem",
        align: "right",
        nowrap: true,
        sticky: "right",
        cell: (row) => (
          <RowActions
            inline={[
              {
                id: "expire",
                label: copy.expireAction,
                icon: <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />,
                tone: "danger",
                disabled: Boolean(alertsData?.read_only) || row.state === "expired",
                onClick: () => void previewExpireSilence(row.id),
              },
            ]}
          />
        ),
      },
    ],
    [alertsData?.read_only, copy, previewExpireSilence],
  )

  if (statusLoading && !status) {
    return <StatePanel kind="loading" title={copy.loadingTitle} />
  }

  if (statusError && !status) {
    return (
      <StatePanel
        kind="error"
        title={copy.errorTitle}
        description={statusError}
        onRetry={() => loadStatus(true).then(() => undefined)}
      />
    )
  }

  const backends: Array<{ name: string; health: BackendHealth }> = [
    { name: "Prometheus", health: status?.prometheus ?? { configured: false, healthy: false } },
    { name: "Loki", health: status?.loki ?? { configured: false, healthy: false } },
    { name: "Alertmanager", health: status?.alertmanager ?? { configured: false, healthy: false } },
  ]

  const confirmRequest: ConfirmActionRequest | null = pendingAction
    ? {
        title: pendingAction.title,
        description: pendingAction.preview.summary,
        risk: pendingAction.preview.risk,
        targetLabel: copy.confirmTarget,
        targetValue: pendingAction.preview.target,
        confirmButtonLabel: copy.confirmBtn,
        cancelButtonLabel: copy.cancelBtn,
        warningBanner: pendingAction.preview.warnings.length > 0
          ? pendingAction.preview.warnings.join(" · ")
          : undefined,
      }
    : null

  return (
    <div className="space-y-4">
      <PageHeader
        title={copy.title}
        meta={
          <div className="flex flex-wrap items-center gap-2" data-testid="observability-connectors">
            {backends.map(({ name, health }, idx) => {
              const stateText = !health.configured
                ? copy.statusUnconfigured
                : health.healthy
                  ? copy.statusHealthy
                  : copy.statusDegraded
              return (
                <Fragment key={name}>
                  {idx > 0 ? <span className="text-muted/50" aria-hidden="true">·</span> : null}
                  <span
                    title={`${name}: ${stateText}`}
                    className="inline-flex items-center gap-1.5 whitespace-nowrap text-xs"
                  >
                    <span className={health.configured ? "text-ink" : "text-muted"}>{name}</span>
                    <span
                      className={`h-1.5 w-1.5 shrink-0 rounded-full ${connectorDotClass(health)}`}
                      aria-label={`${name} ${stateText}`}
                    />
                  </span>
                </Fragment>
              )
            })}
          </div>
        }
        actions={
          <div className="flex flex-wrap items-center gap-2">
            {(status?.links ?? []).map((link) => (
              <a
                key={link.href}
                href={link.href}
                target="_blank"
                rel="noreferrer"
                className="inline-flex h-8 items-center gap-1.5 rounded-md border border-line bg-panel px-2.5 text-xs font-medium text-ink transition-colors hover:bg-neutral-soft"
              >
                <span>{link.label}</span>
                <ExternalLink className="h-3.5 w-3.5 text-muted" aria-hidden="true" />
              </a>
            ))}
            <Button
              variant="secondary"
              size="small"
              aria-label={copy.refresh}
              title={copy.refresh}
              disabled={statusLoading}
              onClick={() => void handleRefreshTab()}
              className="h-8 w-8 p-0"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${statusLoading ? "animate-spin" : ""}`} aria-hidden="true" />
            </Button>
          </div>
        }
      />

      {statusError ? (
        <div role="alert" data-testid="observability-status-error" className="rounded-lg border border-danger/25 bg-danger-soft px-3.5 py-2.5 text-xs text-danger-ink">
          {statusError}
        </div>
      ) : null}

      {notice ? (
        <div role="status" className="flex items-center justify-between gap-3 rounded-lg border border-success/25 bg-success-soft px-3.5 py-2 text-xs text-success-ink">
          <span>{notice}</span>
          <button type="button" onClick={() => setNotice(null)} className="font-medium hover:underline">
            {copy.close}
          </button>
        </div>
      ) : null}

      <div className="flex items-center gap-1 border-b border-line" role="tablist">
        {(
          [
            { id: "logs", label: copy.tabLogs, icon: FileSearch, hasDot: false },
            { id: "metrics", label: copy.tabMetrics, icon: LineChart, hasDot: false },
            { id: "alerts", label: copy.tabAlerts, icon: BellOff, hasDot: firingCount > 0 },
          ] as const
        ).map(({ id, label, icon: Icon, hasDot }) => {
          const active = tab === id
          return (
            <button
              key={id}
              type="button"
              role="tab"
              aria-selected={active}
              onClick={() => setTab(id)}
              className={`-mb-px inline-flex items-center gap-1.5 border-b-2 px-3 py-2 text-xs font-medium transition-colors ${
                active
                  ? "border-accent text-ink"
                  : "border-transparent text-muted hover:text-ink"
              }`}
            >
              <Icon className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{label}</span>
              {hasDot ? <span className="h-1.5 w-1.5 rounded-full bg-danger" aria-hidden="true" /> : null}
            </button>
          )
        })}
      </div>

      {tab === "logs" ? (
        !status?.loki.configured ? (
          <StatePanel kind="empty" title={copy.lokiUnconfiguredTitle} description={copy.lokiUnconfiguredDesc} />
        ) : (
          <div className="space-y-3">
            <form
              className="flex flex-wrap items-center gap-2 rounded-lg border border-line bg-panel p-2.5 shadow-panel"
              onSubmit={(e) => {
                e.preventDefault()
                void runLogQuery()
              }}
            >
              {[
                {
                  label: copy.labelNamespace,
                  value: namespaceFilter,
                  onChange: setNamespaceFilter,
                  options: labelValues.namespace,
                },
                {
                  label: copy.labelApp,
                  value: appFilter,
                  onChange: setAppFilter,
                  options: labelValues.app,
                },
                {
                  label: copy.labelPod,
                  value: podFilter,
                  onChange: setPodFilter,
                  options: labelValues.pod,
                },
                {
                  label: copy.labelLevel,
                  value: levelFilter,
                  onChange: setLevelFilter,
                  options: ["error", "warn", "info", "debug"],
                },
              ].map((item) => (
                <div
                  key={item.label}
                  className="inline-flex h-8 items-center gap-1.5 rounded-md border border-line bg-panel-inset px-2 text-xs"
                >
                  <span className="shrink-0 text-[11px] text-muted">{item.label}</span>
                  <select
                    aria-label={item.label}
                    value={item.value}
                    onChange={(e) => item.onChange(e.target.value)}
                    className="max-w-[9rem] bg-transparent text-xs text-ink focus:outline-none"
                  >
                    <option value="">{copy.allValues}</option>
                    {item.options.map((v) => (
                      <option key={v} value={v}>
                        {v}
                      </option>
                    ))}
                  </select>
                </div>
              ))}

              <div className="inline-flex h-8 items-center gap-1.5 rounded-md border border-line bg-panel-inset px-2 text-xs">
                <span className="shrink-0 text-[11px] text-muted">{copy.labelRange}</span>
                <select
                  aria-label={copy.labelRange}
                  value={rangeFilter}
                  onChange={(e) => setRangeFilter(e.target.value)}
                  className="bg-transparent text-xs tabular-nums text-ink focus:outline-none"
                >
                  {["15m", "1h", "6h", "24h", "7d"].map((r) => (
                    <option key={r} value={r}>
                      {r}
                    </option>
                  ))}
                </select>
              </div>

              <div className="inline-flex h-8 items-center gap-1.5 rounded-md border border-line bg-panel-inset px-2 text-xs">
                <span className="shrink-0 text-[11px] text-muted">{copy.labelLimit}</span>
                <select
                  aria-label={copy.labelLimit}
                  value={limitFilter}
                  onChange={(e) => setLimitFilter(e.target.value)}
                  className="bg-transparent text-xs tabular-nums text-ink focus:outline-none"
                >
                  {["100", "200", "500"].map((l) => (
                    <option key={l} value={l}>
                      {l}
                    </option>
                  ))}
                </select>
              </div>

              <input
                type="text"
                aria-label={copy.labelSearch}
                value={searchFilter}
                onChange={(e) => setSearchFilter(e.target.value)}
                placeholder={copy.searchPlaceholder}
                className="h-8 min-w-[10rem] flex-1 rounded-md border border-line bg-panel-inset px-2.5 text-xs text-ink placeholder:text-muted focus:border-accent focus:outline-none"
              />

              <Button type="submit" variant="primary" size="small" disabled={logsLoading}>
                {copy.runQuery}
              </Button>
            </form>

            {logResult?.query ? (
              <div
                data-testid="generated-logql"
                className="flex items-center gap-2 rounded-md border border-line bg-panel-inset px-3 py-1.5 text-xs"
              >
                <span className="shrink-0 font-medium text-muted">{copy.generatedLogql}</span>
                <code className="truncate font-mono text-ink" title={logResult.query}>
                  {logResult.query}
                </code>
              </div>
            ) : null}

            <LogViewer
              title={copy.logViewerTitle}
              lines={logLines}
              loading={logsLoading}
              error={logsError}
              emptyMessage={copy.logsEmpty}
              defaultShowTimestamps
              defaultWrap
              downloadFileName="observability-loki.log"
            />
          </div>
        )
      ) : null}

      {tab === "metrics" ? (
        !status?.prometheus.configured || (metrics && !metrics.configured) ? (
          <StatePanel kind="empty" title={copy.promUnconfiguredTitle} description={copy.promUnconfiguredDesc} />
        ) : metricsError ? (
          <StatePanel kind="error" title={copy.errorTitle} description={metricsError} onRetry={loadMetrics} />
        ) : metricsLoading && !metrics ? (
          <StatePanel kind="loading" title={copy.loadingTitle} />
        ) : (metrics?.cards ?? []).length === 0 ? (
          <StatePanel kind="empty" title={copy.metricsEmptyTitle} />
        ) : (
          <StatGrid data-testid="metrics-cards-grid">
            {(metrics?.cards ?? []).map((card) => {
              const label = localizeMetricLabel(card, locale)
              return (
                <StatTile
                  key={card.id}
                  label={label}
                  value={card.value}
                  tone={metricTileTone(card.tone)}
                  detail={formatSeriesRange(card, copy.seriesMin, copy.seriesMax)}
                  chart={
                    <Sparkline
                      values={card.series.map((p) => p.value)}
                      color={metricSparklineColor(card.tone)}
                      label={label}
                      width={108}
                      height={32}
                    />
                  }
                />
              )
            })}
          </StatGrid>
        )
      ) : null}

      {tab === "alerts" ? (
        !status?.alertmanager.configured || (alertsData && !alertsData.configured) ? (
          <StatePanel kind="empty" title={copy.amUnconfiguredTitle} description={copy.amUnconfiguredDesc} />
        ) : alertsError && !alertsData ? (
          <StatePanel kind="error" title={copy.errorTitle} description={alertsError} onRetry={loadAlerts} />
        ) : (
          <div className="space-y-5">
            {alertsError ? (
              <p role="alert" className="rounded-lg border border-danger/25 bg-danger-soft px-3.5 py-2 text-xs text-danger-ink">
                {alertsError}
              </p>
            ) : null}

            <div className="space-y-2.5">
              <div className="flex items-center justify-between gap-2">
                <h2 className="text-sm font-semibold text-ink">{copy.alertsHeading}</h2>
                {alertsData?.read_only ? <Badge tone="warning">{copy.readOnlyBadge}</Badge> : null}
              </div>

              <DataTable
                columns={alertColumns}
                rows={visibleAlerts}
                rowKey={(r) => r.fingerprint || `${r.alertname}:${r.starts_at}`}
                density="compact"
                searchable
                searchPlaceholder={copy.searchAlertsPlaceholder}
                toolbar={
                  metaCount > 0 ? (
                    <Button
                      type="button"
                      variant={showMetaAlerts ? "secondary" : "ghost"}
                      size="small"
                      aria-pressed={showMetaAlerts}
                      onClick={() => setShowMetaAlerts((prev) => !prev)}
                      className="h-7 whitespace-nowrap border border-line text-xs"
                    >
                      {copy.showSystemAlerts.replace("{count}", String(metaCount))}
                    </Button>
                  ) : undefined
                }
                loading={alertsLoading}
                emptyTitle={copy.noAlertsTitle}
                data-testid="alerts-table"
              />
            </div>

            <div className="space-y-2.5">
              <div className="flex items-center justify-between gap-2">
                <h2 className="text-sm font-semibold text-ink">{copy.silencesHeading}</h2>
                <Button
                  type="button"
                  variant="secondary"
                  size="small"
                  disabled={Boolean(alertsData?.read_only)}
                  onClick={openBlankSilenceSheet}
                >
                  <Plus className="h-3.5 w-3.5" aria-hidden="true" />
                  {copy.newSilenceBtn}
                </Button>
              </div>

              {(alertsData?.silences ?? []).length === 0 && !alertsLoading ? (
                <StatePanel
                  kind="empty"
                  title={copy.noSilencesTitle}
                  className="min-h-[8rem] py-5"
                  action={
                    <Button
                      type="button"
                      variant="secondary"
                      size="small"
                      disabled={Boolean(alertsData?.read_only)}
                      onClick={openBlankSilenceSheet}
                    >
                      <Plus className="h-3.5 w-3.5" aria-hidden="true" />
                      {copy.newSilenceBtn}
                    </Button>
                  }
                />
              ) : (
                <DataTable
                  columns={silenceColumns}
                  rows={alertsData?.silences ?? []}
                  rowKey={(r) => r.id}
                  density="compact"
                  loading={alertsLoading}
                  emptyTitle={copy.noSilencesTitle}
                  data-testid="silences-table"
                />
              )}
            </div>
          </div>
        )
      ) : null}

      <Sheet
        open={silenceSheetOpen}
        onClose={() => setSilenceSheetOpen(false)}
        title={copy.createSilenceHeading}
        size="md"
        data-testid="create-silence-sheet"
      >
        <div data-rf-plugin="observability" className="space-y-4">
          {formError ? (
            <p role="alert" className="rounded-md bg-danger-soft px-3 py-2 text-xs text-danger-ink">
              {formError}
            </p>
          ) : null}

          <div className="space-y-2">
            {matchers.map((matcher, idx) => (
              <div key={idx} className="grid gap-2 sm:grid-cols-[1fr_1fr_auto_auto] sm:items-center">
                <input
                  type="text"
                  aria-label={`${copy.matcherName} ${idx + 1}`}
                  value={matcher.name}
                  disabled={Boolean(alertsData?.read_only)}
                  onChange={(e) =>
                    setMatchers((prev) =>
                      prev.map((m, i) => (i === idx ? { ...m, name: e.target.value } : m)),
                    )
                  }
                  placeholder={copy.matcherName}
                  className="h-8 rounded-md border border-line bg-panel-inset px-2.5 font-mono text-xs text-ink focus:border-accent focus:outline-none"
                />
                <input
                  type="text"
                  aria-label={`${copy.matcherValue} ${idx + 1}`}
                  value={matcher.value}
                  disabled={Boolean(alertsData?.read_only)}
                  onChange={(e) =>
                    setMatchers((prev) =>
                      prev.map((m, i) => (i === idx ? { ...m, value: e.target.value } : m)),
                    )
                  }
                  placeholder={copy.matcherValue}
                  className="h-8 rounded-md border border-line bg-panel-inset px-2.5 font-mono text-xs text-ink focus:border-accent focus:outline-none"
                />
                <label className="inline-flex items-center gap-1.5 text-xs text-muted">
                  <input
                    type="checkbox"
                    checked={matcher.is_regex}
                    disabled={Boolean(alertsData?.read_only)}
                    onChange={(e) =>
                      setMatchers((prev) =>
                        prev.map((m, i) => (i === idx ? { ...m, is_regex: e.target.checked } : m)),
                      )
                    }
                  />
                  {copy.matcherRegex}
                </label>
                {matchers.length > 1 ? (
                  <Button
                    type="button"
                    variant="ghost"
                    size="small"
                    disabled={Boolean(alertsData?.read_only)}
                    onClick={() => setMatchers((prev) => prev.filter((_, i) => i !== idx))}
                  >
                    {copy.removeMatcher}
                  </Button>
                ) : null}
              </div>
            ))}
            <Button
              type="button"
              variant="secondary"
              size="small"
              disabled={Boolean(alertsData?.read_only)}
              onClick={() => setMatchers((prev) => [...prev, { name: "", value: "", is_regex: false }])}
            >
              <Plus className="h-3.5 w-3.5" aria-hidden="true" />
              {copy.addMatcher}
            </Button>
          </div>

          <div className="space-y-3">
            <label className="block space-y-1 text-xs">
              <span className="font-medium text-muted">{copy.durationMinutes}</span>
              <input
                type="number"
                min={1}
                max={10080}
                value={durationMinutes}
                disabled={Boolean(alertsData?.read_only)}
                onChange={(e) => setDurationMinutes(Number(e.target.value))}
                className="h-8 w-full rounded-md border border-line bg-panel-inset px-2.5 text-xs tabular-nums text-ink focus:border-accent focus:outline-none"
              />
            </label>
            <label className="block space-y-1 text-xs">
              <span className="font-medium text-muted">{copy.silenceComment}</span>
              <input
                type="text"
                value={comment}
                disabled={Boolean(alertsData?.read_only)}
                onChange={(e) => setComment(e.target.value)}
                placeholder={copy.silenceCommentPlaceholder}
                className="h-8 w-full rounded-md border border-line bg-panel-inset px-2.5 text-xs text-ink placeholder:text-muted focus:border-accent focus:outline-none"
              />
            </label>
          </div>

          <div className="flex items-center justify-end gap-2 border-t border-line pt-3">
            <Button type="button" variant="secondary" size="small" onClick={() => setSilenceSheetOpen(false)}>
              {copy.cancelBtn}
            </Button>
            <Button
              type="button"
              variant="primary"
              size="small"
              disabled={Boolean(alertsData?.read_only)}
              onClick={() => void previewCreateSilence()}
            >
              {copy.previewSilenceBtn}
            </Button>
          </div>
        </div>
      </Sheet>

      <ConfirmActionDialog
        open={pendingAction !== null}
        request={confirmRequest}
        pending={actionExecuting}
        error={actionError}
        onConfirm={() => void handleConfirmAction()}
        onCancel={() => {
          if (!actionExecuting) {
            setPendingAction(null)
            setActionError(null)
          }
        }}
      />
    </div>
  )
}
