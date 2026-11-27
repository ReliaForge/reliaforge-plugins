import {
  Badge,
  Button,
  Card,
  CardContent,
  CardHeader,
  ConfirmActionDialog,
  DataTable,
  LogViewer,
  PageHeader,
  StatePanel,
  apiFetch,
  useLocale,
  type ConfirmActionRequest,
  type DataTableColumn,
  type LogLine,
  type PluginPageProps,
} from "@reliaforge/plugin-sdk"
import { Activity, BellOff, ExternalLink, FileSearch, LineChart, Plus, RefreshCw, Trash2 } from "lucide-react"
import { useCallback, useEffect, useMemo, useState } from "react"
import { MetricSparkline } from "./Sparkline"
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
  MetricsSummaryResponse,
  ObservabilityStatusResponse,
  SilenceItem,
  SilenceMatcher,
} from "./types"

type ObsTab = "logs" | "metrics" | "alerts"

function backendBadgeTone(health: BackendHealth): "success" | "danger" | "neutral" {
  if (!health.configured) return "neutral"
  return health.healthy ? "success" : "danger"
}

function metricCardTone(tone: string): "success" | "warning" | "danger" | "neutral" {
  if (tone === "healthy") return "success"
  if (tone === "warning") return "warning"
  if (tone === "danger" || tone === "critical") return "danger"
  return "neutral"
}

function severityTone(severity: string): "danger" | "warning" | "neutral" {
  const norm = severity.toLowerCase()
  if (norm === "critical" || norm === "error") return "danger"
  if (norm === "warning") return "warning"
  return "neutral"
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

  // Loki explorer state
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

  // Metrics state
  const [metrics, setMetrics] = useState<MetricsSummaryResponse | null>(null)
  const [metricsLoading, setMetricsLoading] = useState(false)
  const [metricsError, setMetricsError] = useState<string | null>(null)

  // Alerts & Silences state
  const [alertsData, setAlertsData] = useState<AlertsResponse | null>(null)
  const [alertsLoading, setAlertsLoading] = useState(false)
  const [alertsError, setAlertsError] = useState<string | null>(null)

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

  const prefillSilenceFromAlert = useCallback((alert: AlertItem) => {
    const nextMatchers: SilenceMatcher[] = [
      { name: "alertname", value: alert.alertname, is_regex: false },
    ]
    if (alert.namespace) {
      nextMatchers.push({ name: "namespace", value: alert.namespace, is_regex: false })
    }
    setMatchers(nextMatchers)
    setComment(`Silence ${alert.alertname}`)
    setFormError(null)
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
  }, [comment, copy.confirmSilenceTitle, copy.errorFallback, copy.validationIncompleteMatcher, copy.validationNeedMatcher, durationMinutes, matchers])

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
      level: entry.labels?.level,
      source: entry.labels?.pod || entry.labels?.app || entry.labels?.namespace,
      message: entry.line,
    }))
  }, [logResult])

  const alertColumns = useMemo<DataTableColumn<AlertItem>[]>(
    () => [
      {
        id: "alertname",
        header: copy.colAlertName,
        accessor: (row) => row.alertname,
        cell: (row) => <span className="font-semibold text-ink">{row.alertname}</span>,
      },
      {
        id: "severity",
        header: copy.colSeverity,
        accessor: (row) => row.severity,
        cell: (row) => <Badge tone={severityTone(row.severity)}>{row.severity}</Badge>,
      },
      {
        id: "namespace",
        header: copy.colNamespace,
        accessor: (row) => row.namespace,
        cell: (row) => <span className="font-mono text-xs text-muted">{row.namespace || "cluster"}</span>,
      },
      {
        id: "state",
        header: copy.colState,
        accessor: (row) => row.state,
        cell: (row) => <Badge tone={row.state === "active" ? "danger" : "neutral"}>{row.state}</Badge>,
      },
      {
        id: "summary",
        header: copy.colSummary,
        accessor: (row) => row.summary,
        cell: (row) => <span className="text-xs text-ink">{row.summary}</span>,
      },
      {
        id: "starts_at",
        header: copy.colStartsAt,
        accessor: (row) => row.starts_at,
        numeric: true,
        cell: (row) => <span className="font-mono text-xs text-muted tabular-nums">{row.starts_at}</span>,
      },
      {
        id: "actions",
        header: copy.colActions,
        align: "right",
        cell: (row) => (
          <Button
            type="button"
            variant="secondary"
            size="small"
            disabled={alertsData?.read_only}
            onClick={() => prefillSilenceFromAlert(row)}
          >
            <BellOff className="h-3.5 w-3.5" aria-hidden="true" />
            {copy.silenceAction}
          </Button>
        ),
      },
    ],
    [alertsData?.read_only, copy, prefillSilenceFromAlert],
  )

  const silenceColumns = useMemo<DataTableColumn<SilenceItem>[]>(
    () => [
      {
        id: "matchers",
        header: copy.colMatchers,
        accessor: (row) => row.matchers.map((m) => `${m.name}=${m.value}`).join(", "),
        cell: (row) => (
          <div className="flex flex-wrap gap-1">
            {row.matchers.map((m, idx) => (
              <span
                key={`${m.name}-${idx}`}
                className="rounded border border-line bg-canvas px-1.5 py-0.5 font-mono text-[11px] text-ink"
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
        accessor: (row) => row.created_by,
        cell: (row) => <span className="text-xs text-ink">{row.created_by}</span>,
      },
      {
        id: "comment",
        header: copy.colComment,
        accessor: (row) => row.comment,
        cell: (row) => <span className="text-xs text-muted">{row.comment}</span>,
      },
      {
        id: "ends_at",
        header: copy.colEndsAt,
        accessor: (row) => row.ends_at,
        numeric: true,
        cell: (row) => <span className="font-mono text-xs text-muted tabular-nums">{row.ends_at}</span>,
      },
      {
        id: "state",
        header: copy.colState,
        accessor: (row) => row.state,
        cell: (row) => <Badge tone={row.state === "active" ? "warning" : "neutral"}>{row.state}</Badge>,
      },
      {
        id: "actions",
        header: copy.colActions,
        align: "right",
        cell: (row) => (
          <Button
            type="button"
            variant="danger"
            size="small"
            disabled={alertsData?.read_only || row.state === "expired"}
            onClick={() => void previewExpireSilence(row.id)}
          >
            <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
            {copy.expireAction}
          </Button>
        ),
      },
    ],
    [alertsData?.read_only, copy, previewExpireSilence],
  )

  if (statusLoading && !status) {
    return <StatePanel kind="loading" title={copy.loadingTitle} description={copy.loadingDescription} />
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
    <div className="space-y-6">
      <PageHeader
        eyebrow={copy.eyebrow}
        title={copy.title}
        description={copy.description}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            {(status?.links ?? []).map((link) => (
              <a
                key={link.href}
                href={link.href}
                target="_blank"
                rel="noreferrer"
                className="inline-flex h-10 items-center gap-2 rounded-md border border-line bg-panel px-4 text-sm font-medium text-ink transition-colors hover:bg-neutral-soft"
              >
                <ExternalLink className="h-4 w-4" aria-hidden="true" />
                {link.label}
              </a>
            ))}
            <Button variant="secondary" onClick={() => void handleRefreshTab()}>
              <RefreshCw className="h-4 w-4" aria-hidden="true" />
              {copy.refresh}
            </Button>
          </div>
        }
      />

      {statusError ? (
        <div role="alert" data-testid="observability-status-error" className="rounded-lg border border-danger-ink/20 bg-danger-soft px-4 py-3 text-xs text-danger-ink">
          {statusError}
        </div>
      ) : null}

      {notice ? (
        <div role="status" className="flex items-center justify-between rounded-lg border border-success-ink/20 bg-success-soft px-4 py-2.5 text-xs text-success-ink">
          <span>{notice}</span>
          <button type="button" onClick={() => setNotice(null)} className="font-semibold hover:underline">
            {copy.close}
          </button>
        </div>
      ) : null}

      <section className="flex flex-wrap items-center gap-3 rounded-lg border border-line bg-panel px-4 py-3" data-testid="observability-backends">
        {backends.map(({ name, health }) => (
          <div key={name} className="flex items-center gap-2 rounded-md border border-line bg-canvas px-3 py-1.5 text-xs">
            <Activity className="h-3.5 w-3.5 text-accent" aria-hidden="true" />
            <span className="font-semibold text-ink">{name}</span>
            <Badge tone={backendBadgeTone(health)}>
              {!health.configured
                ? copy.statusUnconfigured
                : health.healthy
                  ? copy.statusHealthy
                  : copy.statusDegraded}
            </Badge>
          </div>
        ))}
      </section>

      <div className="flex flex-wrap gap-2 border-b border-line pb-2" role="tablist">
        {(
          [
            { id: "logs", label: copy.tabLogs, icon: FileSearch },
            { id: "metrics", label: copy.tabMetrics, icon: LineChart },
            { id: "alerts", label: copy.tabAlerts, icon: BellOff },
          ] as const
        ).map(({ id, label, icon: Icon }) => {
          const active = tab === id
          return (
            <button
              key={id}
              type="button"
              role="tab"
              aria-selected={active}
              onClick={() => setTab(id)}
              className={`inline-flex items-center gap-2 rounded-md px-3.5 py-2 text-xs font-semibold transition-colors ${
                active
                  ? "bg-accent-soft text-accent"
                  : "text-muted hover:bg-neutral-soft hover:text-ink"
              }`}
            >
              <Icon className="h-3.5 w-3.5" aria-hidden="true" />
              {label}
            </button>
          )
        })}
      </div>

      {tab === "logs" ? (
        !status?.loki.configured ? (
          <StatePanel kind="empty" title={copy.lokiUnconfiguredTitle} description={copy.lokiUnconfiguredDesc} />
        ) : (
          <div className="space-y-4">
            <Card>
              <CardContent className="py-4">
                <form
                  className="grid gap-3 sm:grid-cols-2 lg:grid-cols-6"
                  onSubmit={(e) => {
                    e.preventDefault()
                    void runLogQuery()
                  }}
                >
                  <label className="space-y-1 text-xs">
                    <span className="font-medium text-muted">{copy.labelNamespace}</span>
                    <select
                      aria-label={copy.labelNamespace}
                      value={namespaceFilter}
                      onChange={(e) => setNamespaceFilter(e.target.value)}
                      className="w-full rounded-md border border-line bg-canvas px-2.5 py-2 text-xs text-ink"
                    >
                      <option value="">{copy.allValues}</option>
                      {labelValues.namespace.map((v) => (
                        <option key={v} value={v}>
                          {v}
                        </option>
                      ))}
                    </select>
                  </label>

                  <label className="space-y-1 text-xs">
                    <span className="font-medium text-muted">{copy.labelApp}</span>
                    <select
                      aria-label={copy.labelApp}
                      value={appFilter}
                      onChange={(e) => setAppFilter(e.target.value)}
                      className="w-full rounded-md border border-line bg-canvas px-2.5 py-2 text-xs text-ink"
                    >
                      <option value="">{copy.allValues}</option>
                      {labelValues.app.map((v) => (
                        <option key={v} value={v}>
                          {v}
                        </option>
                      ))}
                    </select>
                  </label>

                  <label className="space-y-1 text-xs">
                    <span className="font-medium text-muted">{copy.labelPod}</span>
                    <select
                      aria-label={copy.labelPod}
                      value={podFilter}
                      onChange={(e) => setPodFilter(e.target.value)}
                      className="w-full rounded-md border border-line bg-canvas px-2.5 py-2 text-xs text-ink"
                    >
                      <option value="">{copy.allValues}</option>
                      {labelValues.pod.map((v) => (
                        <option key={v} value={v}>
                          {v}
                        </option>
                      ))}
                    </select>
                  </label>

                  <label className="space-y-1 text-xs">
                    <span className="font-medium text-muted">{copy.labelLevel}</span>
                    <select
                      aria-label={copy.labelLevel}
                      value={levelFilter}
                      onChange={(e) => setLevelFilter(e.target.value)}
                      className="w-full rounded-md border border-line bg-canvas px-2.5 py-2 text-xs text-ink"
                    >
                      <option value="">{copy.allValues}</option>
                      <option value="error">error</option>
                      <option value="warn">warn</option>
                      <option value="info">info</option>
                      <option value="debug">debug</option>
                    </select>
                  </label>

                  <label className="space-y-1 text-xs">
                    <span className="font-medium text-muted">{copy.labelRange}</span>
                    <select
                      aria-label={copy.labelRange}
                      value={rangeFilter}
                      onChange={(e) => setRangeFilter(e.target.value)}
                      className="w-full rounded-md border border-line bg-canvas px-2.5 py-2 text-xs text-ink"
                    >
                      {["15m", "1h", "6h", "24h", "7d"].map((r) => (
                        <option key={r} value={r}>
                          {r}
                        </option>
                      ))}
                    </select>
                  </label>

                  <label className="space-y-1 text-xs">
                    <span className="font-medium text-muted">{copy.labelLimit}</span>
                    <select
                      aria-label={copy.labelLimit}
                      value={limitFilter}
                      onChange={(e) => setLimitFilter(e.target.value)}
                      className="w-full rounded-md border border-line bg-canvas px-2.5 py-2 text-xs text-ink"
                    >
                      {["100", "200", "500"].map((l) => (
                        <option key={l} value={l}>
                          {l}
                        </option>
                      ))}
                    </select>
                  </label>

                  <div className="flex flex-col gap-2 sm:col-span-2 lg:col-span-6 lg:flex-row lg:items-end">
                    <label className="flex-1 space-y-1 text-xs">
                      <span className="font-medium text-muted">{copy.labelSearch}</span>
                      <input
                        type="text"
                        aria-label={copy.labelSearch}
                        value={searchFilter}
                        onChange={(e) => setSearchFilter(e.target.value)}
                        placeholder={copy.searchPlaceholder}
                        className="w-full rounded-md border border-line bg-canvas px-3 py-2 text-xs text-ink placeholder:text-muted"
                      />
                    </label>
                    <Button type="submit" variant="primary" size="small" disabled={logsLoading}>
                      {copy.runQuery}
                    </Button>
                  </div>
                </form>
              </CardContent>
            </Card>

            {logResult?.query ? (
              <div
                data-testid="generated-logql"
                className="flex flex-wrap items-center gap-2 rounded-lg border border-line bg-canvas px-3.5 py-2 text-xs"
              >
                <span className="font-semibold text-muted">{copy.generatedLogql}:</span>
                <code className="font-mono text-ink">{logResult.query}</code>
              </div>
            ) : null}

            <LogViewer
              title={copy.logViewerTitle}
              lines={logLines}
              loading={logsLoading}
              error={logsError}
              emptyMessage={copy.logsEmpty}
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
          <StatePanel kind="loading" title={copy.loadingTitle} description={copy.loadingDescription} />
        ) : (metrics?.cards ?? []).length === 0 ? (
          <StatePanel kind="empty" title={copy.metricsEmptyTitle} description={copy.metricsEmptyDesc} />
        ) : (
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3" data-testid="metrics-cards-grid">
            {(metrics?.cards ?? []).map((card) => (
              <Card key={card.id}>
                <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-3">
                  <div>
                    <p className="text-xs font-medium text-muted">{card.label}</p>
                    <p className="mt-1 text-2xl font-semibold tracking-tight tabular-nums text-ink">
                      {card.value}
                    </p>
                  </div>
                  <Badge tone={metricCardTone(card.tone)}>{card.tone}</Badge>
                </CardHeader>
                <CardContent className="pt-4">
                  <MetricSparkline
                    points={card.series}
                    label={card.label}
                    minLabel={copy.seriesMin}
                    maxLabel={copy.seriesMax}
                  />
                </CardContent>
              </Card>
            ))}
          </div>
        )
      ) : null}

      {tab === "alerts" ? (
        !status?.alertmanager.configured || (alertsData && !alertsData.configured) ? (
          <StatePanel kind="empty" title={copy.amUnconfiguredTitle} description={copy.amUnconfiguredDesc} />
        ) : alertsError && !alertsData ? (
          <StatePanel kind="error" title={copy.errorTitle} description={alertsError} onRetry={loadAlerts} />
        ) : (
          <div className="space-y-6">
            {alertsError ? (
              <p role="alert" className="rounded-lg border border-danger-ink/20 bg-danger-soft px-4 py-2.5 text-xs text-danger-ink">
                {alertsError}
              </p>
            ) : null}

            <div className="flex items-center justify-between">
              <h2 className="text-sm font-semibold text-ink">{copy.alertsHeading}</h2>
              {alertsData?.read_only ? <Badge tone="warning">{copy.readOnlyBadge}</Badge> : null}
            </div>

            <DataTable
              columns={alertColumns}
              rows={alertsData?.alerts ?? []}
              rowKey={(r) => r.fingerprint}
              loading={alertsLoading}
              emptyTitle={copy.noAlertsTitle}
              emptyDescription={copy.noAlertsDesc}
              data-testid="alerts-table"
            />

            <h2 className="text-sm font-semibold text-ink">{copy.silencesHeading}</h2>

            <DataTable
              columns={silenceColumns}
              rows={alertsData?.silences ?? []}
              rowKey={(r) => r.id}
              loading={alertsLoading}
              emptyTitle={copy.noSilencesTitle}
              emptyDescription={copy.noSilencesDesc}
              data-testid="silences-table"
            />

            <Card>
              <CardHeader>
                <h3 className="text-sm font-semibold text-ink">{copy.createSilenceHeading}</h3>
              </CardHeader>
              <CardContent className="space-y-4">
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
                        disabled={alertsData?.read_only}
                        onChange={(e) =>
                          setMatchers((prev) =>
                            prev.map((m, i) => (i === idx ? { ...m, name: e.target.value } : m)),
                          )
                        }
                        placeholder={copy.matcherName}
                        className="rounded-md border border-line bg-canvas px-2.5 py-1.5 font-mono text-xs text-ink"
                      />
                      <input
                        type="text"
                        aria-label={`${copy.matcherValue} ${idx + 1}`}
                        value={matcher.value}
                        disabled={alertsData?.read_only}
                        onChange={(e) =>
                          setMatchers((prev) =>
                            prev.map((m, i) => (i === idx ? { ...m, value: e.target.value } : m)),
                          )
                        }
                        placeholder={copy.matcherValue}
                        className="rounded-md border border-line bg-canvas px-2.5 py-1.5 font-mono text-xs text-ink"
                      />
                      <label className="inline-flex items-center gap-1.5 text-xs text-muted">
                        <input
                          type="checkbox"
                          checked={matcher.is_regex}
                          disabled={alertsData?.read_only}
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
                          disabled={alertsData?.read_only}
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
                    disabled={alertsData?.read_only}
                    onClick={() => setMatchers((prev) => [...prev, { name: "", value: "", is_regex: false }])}
                  >
                    <Plus className="h-3.5 w-3.5" aria-hidden="true" />
                    {copy.addMatcher}
                  </Button>
                </div>

                <div className="grid gap-3 sm:grid-cols-[12rem_1fr]">
                  <label className="space-y-1 text-xs">
                    <span className="font-medium text-muted">{copy.durationMinutes}</span>
                    <input
                      type="number"
                      min={1}
                      max={10080}
                      value={durationMinutes}
                      disabled={alertsData?.read_only}
                      onChange={(e) => setDurationMinutes(Number(e.target.value))}
                      className="w-full rounded-md border border-line bg-canvas px-2.5 py-2 text-xs tabular-nums text-ink"
                    />
                  </label>
                  <label className="space-y-1 text-xs">
                    <span className="font-medium text-muted">{copy.silenceComment}</span>
                    <input
                      type="text"
                      value={comment}
                      disabled={alertsData?.read_only}
                      onChange={(e) => setComment(e.target.value)}
                      placeholder={copy.silenceCommentPlaceholder}
                      className="w-full rounded-md border border-line bg-canvas px-2.5 py-2 text-xs text-ink"
                    />
                  </label>
                </div>

                <Button
                  type="button"
                  variant="primary"
                  size="small"
                  disabled={alertsData?.read_only}
                  onClick={() => void previewCreateSilence()}
                >
                  {copy.previewSilenceBtn}
                </Button>
              </CardContent>
            </Card>
          </div>
        )
      ) : null}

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
