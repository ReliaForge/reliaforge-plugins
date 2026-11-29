import {
  Badge,
  Button,
  DataTable,
  RelativeTime,
  RowActions,
  StatePanel,
  Status,
  type DataTableColumn,
  type StatusTone,
} from "@reliaforge/plugin-sdk"
import { BellOff, ChevronLeft, ChevronRight, Play, Plus, Search, Stethoscope, Trash2 } from "lucide-react"
import { useMemo, useState } from "react"
import type { ObservabilityCopy } from "./i18n"
import type {
  AlertItem,
  AlertsResponse,
  PrometheusRuleItem,
  PrometheusRulesResponse,
  SilenceItem,
} from "./types"

type RuleFilter = "all" | "firing" | "pending" | "healthy" | "recording"

const RULES_PAGE_SIZE = 50

export interface AlertsAndRulesPanelProps {
  copy: ObservabilityCopy
  alertsConfigured: boolean
  alertsData: AlertsResponse | null
  alertsLoading: boolean
  alertsError: string | null
  showMetaAlerts: boolean
  onToggleMetaAlerts: () => void
  onRetryAlerts: () => void
  onOpenTriage: (alert: AlertItem) => void
  onOpenSilenceFromAlert: (alert: AlertItem) => void
  onOpenBlankSilence: () => void
  onExpireSilence: (silenceId: string) => void
  rulesConfigured: boolean
  rulesData: PrometheusRulesResponse | null
  rulesLoading: boolean
  rulesError: string | null
  onRetryRules: () => void
  onRunRulePromql: (expr: string) => void
}

function isMetaAlert(alert: AlertItem): boolean {
  return (
    Boolean(alert.is_meta)
    || alert.alertname === "Watchdog"
    || alert.alertname === "InfoInhibitor"
    || alert.severity.trim().toLowerCase() === "none"
  )
}

function isMetaRule(rule: PrometheusRuleItem): boolean {
  return (
    Boolean(rule.is_meta)
    || rule.name === "Watchdog"
    || rule.name === "InfoInhibitor"
    || rule.severity.trim().toLowerCase() === "none"
  )
}

function alertTargetLabel(alert: AlertItem): string {
  return (
    alert.labels?.job_name
    || alert.labels?.pod
    || alert.labels?.instance
    || ""
  )
}

function alertStateRank(alert: AlertItem): number {
  if (isMetaAlert(alert)) return 3
  if ((alert.silenced_by ?? []).length > 0) return 2
  const norm = alert.state.trim().toLowerCase()
  if (norm === "suppressed" || norm === "inhibited" || (alert.inhibited_by ?? []).length > 0) {
    return 1
  }
  if (norm === "active") return 0
  return 2
}

function severityRank(severity: string): number {
  const norm = severity.trim().toLowerCase()
  if (norm === "critical") return 0
  if (norm === "error") return 1
  if (norm === "warning") return 2
  if (norm === "info") return 3
  return 4
}

function sortAlerts(alerts: readonly AlertItem[]): AlertItem[] {
  return [...alerts].sort((a, b) => {
    const stateDiff = alertStateRank(a) - alertStateRank(b)
    if (stateDiff !== 0) return stateDiff
    const sevDiff = severityRank(a.severity) - severityRank(b.severity)
    if (sevDiff !== 0) return sevDiff
    return b.starts_at.localeCompare(a.starts_at) || a.alertname.localeCompare(b.alertname)
  })
}

function resolveAlertState(
  alert: AlertItem,
  copy: ObservabilityCopy,
): { value: string; tone?: StatusTone; label?: string } {
  if (isMetaAlert(alert)) {
    return { value: alert.state, tone: "neutral" }
  }
  if ((alert.silenced_by ?? []).length > 0) {
    return { value: "silenced", tone: "neutral", label: copy.alertStateSilenced }
  }
  const norm = alert.state.trim().toLowerCase()
  if (norm === "suppressed" || norm === "inhibited" || (alert.inhibited_by ?? []).length > 0) {
    return { value: "inhibited", tone: "neutral", label: copy.alertStateInhibited }
  }
  return { value: alert.state }
}

function resolveSeverityStatus(
  severity: string,
  copy: ObservabilityCopy,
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
  copy: ObservabilityCopy,
): { tone: StatusTone; label: string } {
  const norm = state.trim().toLowerCase()
  if (norm === "active") return { tone: "info", label: copy.silenceActive }
  if (norm === "pending") return { tone: "warning", label: copy.silencePending }
  return { tone: "neutral", label: copy.silenceExpired }
}

function resolveRuleState(
  state: PrometheusRuleItem["state"],
  copy: ObservabilityCopy,
): { tone: StatusTone; label: string } {
  if (state === "firing") return { tone: "danger", label: copy.rulesStateFiring }
  if (state === "pending") return { tone: "warning", label: copy.rulesStatePending }
  if (state === "inactive") return { tone: "success", label: copy.rulesStateInactive }
  if (state === "recording") return { tone: "info", label: copy.rulesStateRecording }
  return { tone: "neutral", label: state }
}

function formatRuleDuration(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds <= 0) return "—"
  if (seconds >= 86400 && seconds % 86400 === 0) return `${seconds / 86400}d`
  if (seconds >= 3600 && seconds % 3600 === 0) return `${seconds / 3600}h`
  if (seconds >= 60 && seconds % 60 === 0) return `${seconds / 60}m`
  if (seconds >= 60) return `${Math.floor(seconds / 60)}m${seconds % 60}s`
  return `${seconds}s`
}

export function AlertsAndRulesPanel({
  copy,
  alertsConfigured,
  alertsData,
  alertsLoading,
  alertsError,
  showMetaAlerts,
  onToggleMetaAlerts,
  onRetryAlerts,
  onOpenTriage,
  onOpenSilenceFromAlert,
  onOpenBlankSilence,
  onExpireSilence,
  rulesConfigured,
  rulesData,
  rulesLoading,
  rulesError,
  onRetryRules,
  onRunRulePromql,
}: AlertsAndRulesPanelProps) {
  const [ruleFilter, setRuleFilter] = useState<RuleFilter>("all")
  const [showMetaRules, setShowMetaRules] = useState(false)
  const [ruleSearch, setRuleSearch] = useState("")
  const [rulePage, setRulePage] = useState(1)

  const alertsUnconfigured = !alertsConfigured || Boolean(alertsData && !alertsData.configured)
  const rulesUnconfigured = !rulesConfigured || Boolean(rulesData && !rulesData.configured)

  const allAlerts = useMemo(() => alertsData?.alerts ?? [], [alertsData])
  const metaCount = useMemo(
    () => alertsData?.meta_count ?? allAlerts.filter(isMetaAlert).length,
    [alertsData?.meta_count, allAlerts],
  )
  const visibleAlerts = useMemo(
    () => sortAlerts(showMetaAlerts ? allAlerts : allAlerts.filter((a) => !isMetaAlert(a))),
    [allAlerts, showMetaAlerts],
  )

  const allRules = useMemo(() => rulesData?.rules ?? [], [rulesData])
  const metaRulesCount = useMemo(() => allRules.filter(isMetaRule).length, [allRules])
  const visibleRules = useMemo(
    () => (showMetaRules ? allRules : allRules.filter((r) => !isMetaRule(r))),
    [allRules, showMetaRules],
  )

  const rulesByFilter = useMemo(() => {
    if (ruleFilter === "firing") return visibleRules.filter((r) => r.state === "firing")
    if (ruleFilter === "pending") return visibleRules.filter((r) => r.state === "pending")
    if (ruleFilter === "healthy") {
      return visibleRules.filter((r) => r.kind === "alerting" && r.state === "inactive")
    }
    if (ruleFilter === "recording") {
      return visibleRules.filter((r) => r.kind === "recording" || r.state === "recording")
    }
    return visibleRules
  }, [ruleFilter, visibleRules])

  const filteredRules = useMemo(() => {
    const q = ruleSearch.trim().toLowerCase()
    if (!q) return rulesByFilter
    return rulesByFilter.filter((r) =>
      [r.name, r.group, r.expr, r.summary, r.severity]
        .join(" ")
        .toLowerCase()
        .includes(q),
    )
  }, [ruleSearch, rulesByFilter])

  const totalRulePages = Math.max(1, Math.ceil(filteredRules.length / RULES_PAGE_SIZE))
  const currentRulePage = Math.min(rulePage, totalRulePages)
  const paginatedRules = useMemo(() => {
    const startIdx = (currentRulePage - 1) * RULES_PAGE_SIZE
    return filteredRules.slice(startIdx, startIdx + RULES_PAGE_SIZE)
  }, [currentRulePage, filteredRules])

  const ruleFilterOptions = useMemo(
    () => [
      { id: "all" as const, label: copy.rulesFilterAll, count: visibleRules.length },
      {
        id: "firing" as const,
        label: copy.rulesFilterFiring,
        count: visibleRules.filter((r) => r.state === "firing").length,
      },
      {
        id: "pending" as const,
        label: copy.rulesFilterPending,
        count: visibleRules.filter((r) => r.state === "pending").length,
      },
      {
        id: "healthy" as const,
        label: copy.rulesFilterHealthy,
        count: visibleRules.filter((r) => r.kind === "alerting" && r.state === "inactive").length,
      },
      {
        id: "recording" as const,
        label: copy.rulesFilterRecording,
        count: visibleRules.filter((r) => r.kind === "recording" || r.state === "recording").length,
      },
    ],
    [
      copy.rulesFilterAll,
      copy.rulesFilterFiring,
      copy.rulesFilterHealthy,
      copy.rulesFilterPending,
      copy.rulesFilterRecording,
      visibleRules,
    ],
  )

  const alertColumns = useMemo<DataTableColumn<AlertItem>[]>(
    () => [
      {
        id: "alertname",
        header: copy.colAlertName,
        minWidth: "12rem",
        truncate: true,
        accessor: (row) => {
          const target = alertTargetLabel(row)
          return target ? `${row.alertname} ${target}` : row.alertname
        },
        cell: (row) => {
          const target = alertTargetLabel(row)
          return (
            <div className="min-w-0 space-y-0.5">
              <div className="flex items-center gap-1.5 min-w-0">
                <span className="truncate font-medium text-ink">{row.alertname}</span>
                {isMetaAlert(row) ? <Badge tone="neutral">{copy.systemTag}</Badge> : null}
              </div>
              {target ? (
                <div className="truncate font-mono text-[11px] text-muted" title={target}>
                  {target}
                </div>
              ) : null}
            </div>
          )
        },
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
        accessor: (row) => resolveAlertState(row, copy).label ?? row.state,
        cell: (row) => {
          const resolved = resolveAlertState(row, copy)
          return <Status value={resolved.value} tone={resolved.tone} label={resolved.label} />
        },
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
        width: "5.5rem",
        align: "right",
        nowrap: true,
        sticky: "right",
        cell: (row) => (
          <RowActions
            inline={[
              {
                id: "triage",
                label: copy.triageAction,
                icon: <Stethoscope className="h-3.5 w-3.5" aria-hidden="true" />,
                onClick: () => onOpenTriage(row),
              },
              {
                id: "silence",
                label: copy.silenceAction,
                icon: <BellOff className="h-3.5 w-3.5" aria-hidden="true" />,
                disabled: Boolean(alertsData?.read_only),
                onClick: () => onOpenSilenceFromAlert(row),
              },
            ]}
          />
        ),
      },
    ],
    [alertsData?.read_only, copy, onOpenSilenceFromAlert, onOpenTriage],
  )

  const ruleColumns = useMemo<DataTableColumn<PrometheusRuleItem>[]>(
    () => [
      {
        id: "name",
        header: copy.rulesColName,
        minWidth: "11rem",
        truncate: true,
        accessor: (row) => row.name,
        cell: (row) => (
          <div className="flex items-center gap-1.5 min-w-0">
            <span className="truncate font-medium text-ink" title={row.summary || row.name}>
              {row.name}
            </span>
            {isMetaRule(row) ? <Badge tone="neutral">{copy.systemTag}</Badge> : null}
            {row.active_count > 0 ? (
              <Badge tone={row.state === "firing" ? "danger" : "warning"} className="shrink-0 tabular-nums">
                {row.active_count}
              </Badge>
            ) : null}
          </div>
        ),
      },
      {
        id: "group",
        header: copy.rulesColGroup,
        width: "8.5rem",
        truncate: true,
        hideBelow: "md",
        accessor: (row) => row.group,
        cell: (row) => <span className="font-mono text-xs text-muted">{row.group || "—"}</span>,
      },
      {
        id: "kind",
        header: copy.rulesColKind,
        width: "6rem",
        nowrap: true,
        accessor: (row) => row.kind,
        cell: (row) => (
          <Badge tone={row.kind === "recording" ? "info" : "neutral"}>
            {row.kind === "recording" ? copy.rulesKindRecording : copy.rulesKindAlerting}
          </Badge>
        ),
      },
      {
        id: "state",
        header: copy.rulesColState,
        width: "6.5rem",
        nowrap: true,
        accessor: (row) => row.state,
        cell: (row) => {
          const resolved = resolveRuleState(row.state, copy)
          return <Status value={row.state} tone={resolved.tone} label={resolved.label} />
        },
      },
      {
        id: "severity",
        header: copy.rulesColSeverity,
        width: "6rem",
        nowrap: true,
        hideBelow: "sm",
        accessor: (row) => row.severity,
        cell: (row) => {
          if (!row.severity || row.severity.trim() === "") {
            return <span className="text-xs text-muted">—</span>
          }
          const resolved = resolveSeverityStatus(row.severity, copy)
          return <Status value={row.severity} tone={resolved.tone} label={resolved.label} />
        },
      },
      {
        id: "duration_seconds",
        header: copy.rulesColDuration,
        width: "4.5rem",
        numeric: true,
        hideBelow: "lg",
        accessor: (row) => row.duration_seconds,
        cell: (row) => (
          <span className="font-mono text-xs text-muted">{formatRuleDuration(row.duration_seconds)}</span>
        ),
      },
      {
        id: "evaluation_ms",
        header: copy.rulesColEval,
        width: "5.5rem",
        numeric: true,
        hideBelow: "lg",
        accessor: (row) => row.evaluation_ms,
        cell: (row) => (
          <span className="font-mono text-xs text-muted">
            {Number.isFinite(row.evaluation_ms) ? `${row.evaluation_ms.toFixed(1)} ms` : "—"}
          </span>
        ),
      },
      {
        id: "expr",
        header: copy.rulesColExpr,
        minWidth: "12rem",
        truncate: true,
        hideBelow: "lg",
        accessor: (row) => row.expr,
        cell: (row) => <code className="font-mono text-xs text-ink">{row.expr || "—"}</code>,
      },
      {
        id: "actions",
        header: copy.colActions,
        width: "4.5rem",
        align: "right",
        nowrap: true,
        sticky: "right",
        cell: (row) => (
          <RowActions
            inline={[
              {
                id: "run-promql",
                label: copy.rulesRunPromql,
                icon: <Play className="h-3.5 w-3.5" aria-hidden="true" />,
                disabled: !row.expr.trim(),
                onClick: () => onRunRulePromql(row.expr),
              },
            ]}
          />
        ),
      },
    ],
    [copy, onRunRulePromql],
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
                onClick: () => onExpireSilence(row.id),
              },
            ]}
          />
        ),
      },
    ],
    [alertsData?.read_only, copy, onExpireSilence],
  )

  const pageStart = filteredRules.length === 0 ? 0 : (currentRulePage - 1) * RULES_PAGE_SIZE + 1
  const pageEnd = Math.min(filteredRules.length, currentRulePage * RULES_PAGE_SIZE)

  return (
    <div className="space-y-5">
      {alertsUnconfigured ? (
        <StatePanel
          kind="empty"
          title={copy.amUnconfiguredTitle}
          description={copy.amUnconfiguredDesc}
          className="min-h-[8rem] py-5"
        />
      ) : alertsError && !alertsData ? (
        <StatePanel
          kind="error"
          title={copy.errorTitle}
          description={alertsError}
          onRetry={async () => {
            onRetryAlerts()
          }}
        />
      ) : (
        <div className="space-y-2.5">
          {alertsError ? (
            <p role="alert" className="rounded-lg border border-danger/25 bg-danger-soft px-3.5 py-2 text-xs text-danger-ink">
              {alertsError}
            </p>
          ) : null}

          <div className="flex items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-ink">{copy.alertsHeading}</h2>
            {alertsData?.read_only ? <Badge tone="warning">{copy.readOnlyBadge}</Badge> : null}
          </div>

          <DataTable
            columns={alertColumns}
            rows={visibleAlerts}
            rowKey={(r) => r.fingerprint || `${r.alertname}:${alertTargetLabel(r)}:${r.starts_at}`}
            density="compact"
            searchable
            searchPlaceholder={copy.searchAlertsPlaceholder}
            onRowClick={onOpenTriage}
            toolbar={
              metaCount > 0 ? (
                <Button
                  type="button"
                  data-testid="alerts-toggle-heartbeat"
                  variant={showMetaAlerts ? "secondary" : "ghost"}
                  size="small"
                  aria-pressed={showMetaAlerts}
                  onClick={onToggleMetaAlerts}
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
      )}

      {!rulesUnconfigured ? (
        <section data-testid="prometheus-rules-panel" className="space-y-2.5">
          <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <h2 className="text-sm font-semibold text-ink">{copy.rulesHeading}</h2>
              <p className="text-xs text-muted">{copy.rulesSubtitle}</p>
            </div>

            <div className="flex flex-wrap items-center gap-1" role="group" aria-label={copy.rulesHeading}>
              {ruleFilterOptions.map((opt) => {
                const active = ruleFilter === opt.id
                const countToneClass =
                  !active && opt.count > 0 && opt.id === "firing"
                    ? "text-danger-ink"
                    : !active && opt.count > 0 && opt.id === "pending"
                      ? "text-warning-ink"
                      : "opacity-80"
                return (
                  <button
                    key={opt.id}
                    type="button"
                    aria-pressed={active}
                    data-testid={`rules-filter-${opt.id}`}
                    onClick={() => {
                      setRuleFilter(opt.id)
                      setRulePage(1)
                    }}
                    className={`inline-flex h-7 items-center gap-1.5 rounded-md border px-2.5 text-xs font-medium transition-colors ${
                      active
                        ? "border-accent bg-accent-soft text-accent"
                        : "border-line bg-panel-inset text-muted hover:text-ink"
                    }`}
                  >
                    <span>{opt.label}</span>
                    <span className={`tabular-nums ${countToneClass}`}>{opt.count}</span>
                  </button>
                )
              })}
            </div>
          </div>

          {rulesError && !rulesData ? (
            <StatePanel
              kind="error"
              title={copy.errorTitle}
              description={rulesError}
              onRetry={async () => {
                onRetryRules()
              }}
            />
          ) : (
            <>
              {rulesError ? (
                <p
                  role="alert"
                  className="rounded-lg border border-danger/25 bg-danger-soft px-3.5 py-2 text-xs text-danger-ink"
                >
                  {rulesError}
                </p>
              ) : null}

              <DataTable
                columns={ruleColumns}
                rows={paginatedRules}
                rowKey={(r) => `${r.group}:${r.kind}:${r.name}:${r.expr}`}
                density="compact"
                emptyTitle={copy.rulesEmpty}
                loading={rulesLoading}
                onRowClick={(row) => onRunRulePromql(row.expr)}
                toolbar={
                  <div className="flex flex-1 flex-wrap items-center gap-2">
                    <div className="flex min-w-[12rem] max-w-xs flex-1 items-center gap-1.5 rounded-md border border-line bg-panel px-2.5 py-1">
                      <Search className="h-3.5 w-3.5 shrink-0 text-muted" aria-hidden="true" />
                      <input
                        type="search"
                        value={ruleSearch}
                        onChange={(e) => {
                          setRuleSearch(e.target.value)
                          setRulePage(1)
                        }}
                        placeholder={copy.rulesSearchPlaceholder}
                        aria-label={copy.rulesSearchPlaceholder}
                        className="w-full bg-transparent text-xs text-ink placeholder:text-muted focus:outline-none"
                      />
                    </div>
                    {metaRulesCount > 0 ? (
                      <Button
                        type="button"
                        data-testid="rules-toggle-heartbeat"
                        variant={showMetaRules ? "secondary" : "ghost"}
                        size="small"
                        aria-pressed={showMetaRules}
                        onClick={() => {
                          setShowMetaRules((prev) => !prev)
                          setRulePage(1)
                        }}
                        className="h-7 whitespace-nowrap border border-line text-xs"
                      >
                        {copy.showSystemAlerts.replace("{count}", String(metaRulesCount))}
                      </Button>
                    ) : null}
                  </div>
                }
                data-testid="prometheus-rules-table"
              />

              {filteredRules.length > RULES_PAGE_SIZE ? (
                <div
                  data-testid="rules-pagination"
                  className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-line bg-panel px-3 py-2 text-xs"
                >
                  <span className="tabular-nums text-muted">
                    {copy.rulesPaginationSummary
                      .replace("{start}", String(pageStart))
                      .replace("{end}", String(pageEnd))
                      .replace("{total}", String(filteredRules.length))}
                  </span>

                  <div className="flex items-center gap-2">
                    <Button
                      type="button"
                      variant="secondary"
                      size="small"
                      disabled={currentRulePage <= 1}
                      onClick={() => setRulePage((p) => Math.max(1, p - 1))}
                    >
                      <ChevronLeft className="h-3.5 w-3.5" aria-hidden="true" />
                      {copy.rulesPrevPage}
                    </Button>
                    <span
                      data-testid="rules-page-counter"
                      className="font-mono text-xs font-medium tabular-nums text-ink"
                    >
                      {copy.rulesPageCounter
                        .replace("{page}", String(currentRulePage))
                        .replace("{totalPages}", String(totalRulePages))}
                    </span>
                    <Button
                      type="button"
                      variant="secondary"
                      size="small"
                      disabled={currentRulePage >= totalRulePages}
                      onClick={() => setRulePage((p) => Math.min(totalRulePages, p + 1))}
                    >
                      {copy.rulesNextPage}
                      <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" />
                    </Button>
                  </div>
                </div>
              ) : null}
            </>
          )}
        </section>
      ) : null}

      {!alertsUnconfigured && !(alertsError && !alertsData) ? (
        <div className="space-y-2.5">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-ink">{copy.silencesHeading}</h2>
            <Button
              type="button"
              variant="secondary"
              size="small"
              disabled={Boolean(alertsData?.read_only)}
              onClick={onOpenBlankSilence}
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
                  onClick={onOpenBlankSilence}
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
      ) : null}
    </div>
  )
}
