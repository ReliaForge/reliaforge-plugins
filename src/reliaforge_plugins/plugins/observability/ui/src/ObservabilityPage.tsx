import {
  Button,
  ConfirmActionDialog,
  PageHeader,
  Sheet,
  Sparkline,
  StatGrid,
  StatTile,
  StatePanel,
  apiFetch,
  useLocale,
  type ConfirmActionRequest,
  type PluginPageProps,
  type SparklineColor,
  type StatTileProps,
} from "@reliaforge/plugin-sdk"
import {
  BellOff,
  ExternalLink,
  FileSearch,
  GitBranch,
  LineChart,
  Plus,
  RefreshCw,
} from "lucide-react"
import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react"
import { AlertTriageSheet } from "./AlertTriageSheet"
import { AlertsAndRulesPanel } from "./AlertsAndRulesPanel"
import { LogsExplorerPanel, type LogsFilterOverrides } from "./LogsExplorerPanel"
import { PromqlExplorerPanel } from "./PromqlExplorerPanel"
import { ScrapeTargetsPanel } from "./ScrapeTargetsPanel"
import { ServiceFlowMapPanel } from "./ServiceFlowMapPanel"
import { TopConsumersGrid } from "./TopConsumersGrid"
import { TraceWaterfallSheet } from "./TraceWaterfallSheet"
import { getObservabilityCopy } from "./i18n"
import type {
  ActionExecuteResponse,
  ActionPreviewResponse,
  AlertCorrelationResponse,
  AlertItem,
  AlertsResponse,
  BackendHealth,
  FlowVerdictFilter,
  LogLabelValuesResponse,
  LogLabelsResponse,
  LogQueryResponse,
  MetricCard,
  MetricsSummaryResponse,
  ObservabilityStatusResponse,
  PrometheusRuleItem,
  PrometheusRulesResponse,
  PromqlExploreMode,
  PromqlExploreRange,
  PromqlExploreResponse,
  ScrapeTargetsResponse,
  ServiceFlowMapResponse,
  SilenceMatcher,
  TopConsumersResponse,
  TraceDetailResponse,
  TraceSearchResponse,
  TraceServicesResponse,
  TraceStatusFilter,
  TraceTimeRange,
} from "./types"

type ObsTab = "metrics" | "logs" | "traces" | "alerts"

const DEFAULT_PROMQL_QUERY = '100 * (1 - avg(rate(node_cpu_seconds_total{mode="idle"}[5m])))'

function readInitialUrlContext(): {
  tab: ObsTab
  namespace: string
  pod: string
  app: string
} {
  if (typeof window === "undefined") {
    return { tab: "metrics", namespace: "", pod: "", app: "" }
  }
  try {
    const params = new URLSearchParams(window.location.search)
    const rawTab = params.get("tab")?.trim().toLowerCase()
    const tab: ObsTab =
      rawTab === "metrics" || rawTab === "logs" || rawTab === "traces" || rawTab === "alerts"
        ? rawTab
        : "metrics"
    return {
      tab,
      namespace: params.get("ns")?.trim() || params.get("namespace")?.trim() || "",
      pod: params.get("pod")?.trim() || "",
      app: params.get("app")?.trim() || params.get("service")?.trim() || "",
    }
  } catch {
    return { tab: "metrics", namespace: "", pod: "", app: "" }
  }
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
  const initialUrl = useMemo(() => readInitialUrlContext(), [])

  const [tab, setTab] = useState<ObsTab>(initialUrl.tab)
  const [status, setStatus] = useState<ObservabilityStatusResponse | null>(null)
  const [statusLoading, setStatusLoading] = useState(true)
  const [statusError, setStatusError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  // Pillar 1: Metrics
  const [metrics, setMetrics] = useState<MetricsSummaryResponse | null>(null)
  const [metricsLoading, setMetricsLoading] = useState(false)
  const [metricsError, setMetricsError] = useState<string | null>(null)

  const [topConsumers, setTopConsumers] = useState<TopConsumersResponse | null>(null)
  const [topConsumersLoading, setTopConsumersLoading] = useState(false)
  const [topConsumersError, setTopConsumersError] = useState<string | null>(null)

  const [promqlQuery, setPromqlQuery] = useState(DEFAULT_PROMQL_QUERY)
  const [promqlMode, setPromqlMode] = useState<PromqlExploreMode>("range")
  const [promqlRange, setPromqlRange] = useState<PromqlExploreRange>("1h")
  const [promqlResult, setPromqlResult] = useState<PromqlExploreResponse | null>(null)
  const [promqlLoading, setPromqlLoading] = useState(false)
  const [promqlError, setPromqlError] = useState<string | null>(null)

  const [scrapeTargets, setScrapeTargets] = useState<ScrapeTargetsResponse | null>(null)
  const [scrapeTargetsLoading, setScrapeTargetsLoading] = useState(false)
  const [scrapeTargetsError, setScrapeTargetsError] = useState<string | null>(null)

  // Pillar 2: Logs
  const [labelValues, setLabelValues] = useState<Record<string, string[]>>({
    namespace: [],
    app: [],
    pod: [],
  })
  const [namespaceFilter, setNamespaceFilter] = useState(
    initialUrl.tab === "logs" ? initialUrl.namespace : "",
  )
  const [appFilter, setAppFilter] = useState(initialUrl.tab === "logs" ? initialUrl.app : "")
  const [podFilter, setPodFilter] = useState(initialUrl.tab === "logs" ? initialUrl.pod : "")
  const [levelFilter, setLevelFilter] = useState("")
  const [rangeFilter, setRangeFilter] = useState("1h")
  const [limitFilter, setLimitFilter] = useState("200")
  const [searchFilter, setSearchFilter] = useState("")
  const [excludeNoise, setExcludeNoise] = useState(false)
  const [logBucketStart, setLogBucketStart] = useState<number | null>(null)
  const [logBucketEnd, setLogBucketEnd] = useState<number | null>(null)
  const [logResult, setLogResult] = useState<LogQueryResponse | null>(null)
  const [logsLoading, setLogsLoading] = useState(false)
  const [logsError, setLogsError] = useState<string | null>(null)

  // Pillar 3: Service Flow Map (Hubble eBPF / K8s+Tempo) & Tempo Traces
  const [flowNamespaceFilter, setFlowNamespaceFilter] = useState(
    initialUrl.tab === "traces" ? initialUrl.namespace : "",
  )
  const [flowVerdictFilter, setFlowVerdictFilter] = useState<FlowVerdictFilter>("all")
  const [flowHideSystemNoise, setFlowHideSystemNoise] = useState(true)
  const [flowMap, setFlowMap] = useState<ServiceFlowMapResponse | null>(null)
  const [flowMapLoading, setFlowMapLoading] = useState(false)
  const [flowMapError, setFlowMapError] = useState<string | null>(null)

  const [traceServices, setTraceServices] = useState<string[]>([])
  const [traceServiceFilter, setTraceServiceFilter] = useState(
    initialUrl.tab === "traces" ? initialUrl.app : "",
  )
  const [traceStatusFilter, setTraceStatusFilter] = useState<TraceStatusFilter>("all")
  const [traceMinDurationMs, setTraceMinDurationMs] = useState("")
  const [traceRangeFilter, setTraceRangeFilter] = useState<TraceTimeRange>("1h")
  const [directTraceId, setDirectTraceId] = useState("")
  const [tracesData, setTracesData] = useState<TraceSearchResponse | null>(null)
  const [tracesLoading, setTracesLoading] = useState(false)
  const [tracesError, setTracesError] = useState<string | null>(null)

  const [waterfallOpen, setWaterfallOpen] = useState(false)
  const [waterfallTraceId, setWaterfallTraceId] = useState<string | null>(null)
  const [waterfallTrace, setWaterfallTrace] = useState<TraceDetailResponse | null>(null)
  const [waterfallLoading, setWaterfallLoading] = useState(false)
  const [waterfallError, setWaterfallError] = useState<string | null>(null)

  // Pillar 4: Alerts & Rules
  const [alertsData, setAlertsData] = useState<AlertsResponse | null>(null)
  const [alertsLoading, setAlertsLoading] = useState(false)
  const [alertsError, setAlertsError] = useState<string | null>(null)
  const [showMetaAlerts, setShowMetaAlerts] = useState(false)

  const [rulesData, setRulesData] = useState<PrometheusRulesResponse | null>(null)
  const [rulesLoading, setRulesLoading] = useState(false)
  const [rulesError, setRulesError] = useState<string | null>(null)

  const [triageOpen, setTriageOpen] = useState(false)
  const [triageAlert, setTriageAlert] = useState<AlertItem | null>(null)
  const [triageData, setTriageData] = useState<AlertCorrelationResponse | null>(null)
  const [triageLoading, setTriageLoading] = useState(false)
  const [triageError, setTriageError] = useState<string | null>(null)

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

  const traceDetailReqRef = useRef(0)
  const promqlReqRef = useRef(0)

  const selectTab = useCallback((nextTab: ObsTab) => {
    setTab(nextTab)
    if (typeof window === "undefined") return
    try {
      if (window.location.protocol !== "http:" && window.location.protocol !== "https:") {
        return
      }
      const params = new URLSearchParams(window.location.search)
      params.set("tab", nextTab)
      const nextSearch = params.toString()
      const nextUrl = `${window.location.pathname}${nextSearch ? `?${nextSearch}` : ""}${window.location.hash}`
      window.history.replaceState(window.history.state, "", nextUrl)
    } catch {
      // Ignore restricted history API contexts.
    }
  }, [])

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

  const runLogQuery = useCallback(
    async (overrides?: LogsFilterOverrides) => {
      const nextNamespace =
        overrides?.namespace !== undefined ? overrides.namespace : namespaceFilter
      const nextApp = overrides?.app !== undefined ? overrides.app : appFilter
      const nextPod = overrides?.pod !== undefined ? overrides.pod : podFilter
      const nextLevel = overrides?.level !== undefined ? overrides.level : levelFilter
      const nextSearch = overrides?.search !== undefined ? overrides.search : searchFilter
      const nextExcludeNoise =
        overrides?.excludeNoise !== undefined ? overrides.excludeNoise : excludeNoise
      const nextStart = overrides?.start !== undefined ? overrides.start : logBucketStart
      const nextEnd = overrides?.end !== undefined ? overrides.end : logBucketEnd

      if (overrides?.namespace !== undefined) setNamespaceFilter(overrides.namespace)
      if (overrides?.app !== undefined) setAppFilter(overrides.app)
      if (overrides?.pod !== undefined) setPodFilter(overrides.pod)
      if (overrides?.level !== undefined) setLevelFilter(overrides.level)
      if (overrides?.search !== undefined) setSearchFilter(overrides.search)
      if (overrides?.excludeNoise !== undefined) setExcludeNoise(overrides.excludeNoise)
      if (overrides?.start !== undefined) setLogBucketStart(overrides.start)
      if (overrides?.end !== undefined) setLogBucketEnd(overrides.end)

      setLogsLoading(true)
      setLogsError(null)
      try {
        const params = new URLSearchParams()
        if (nextNamespace) params.set("namespace", nextNamespace)
        if (nextApp) params.set("app", nextApp)
        if (nextPod) params.set("pod", nextPod)
        if (nextLevel) params.set("level", nextLevel)
        if (nextSearch.trim()) params.set("search", nextSearch.trim())
        if (nextExcludeNoise) params.set("exclude_noise", "true")
        if (nextStart !== null && nextEnd !== null) {
          params.set("start", String(nextStart))
          params.set("end", String(nextEnd))
        }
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
    },
    [
      appFilter,
      copy.errorFallback,
      excludeNoise,
      levelFilter,
      limitFilter,
      logBucketEnd,
      logBucketStart,
      namespaceFilter,
      podFilter,
      rangeFilter,
      searchFilter,
    ],
  )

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

  const loadTopConsumers = useCallback(async () => {
    setTopConsumersLoading(true)
    setTopConsumersError(null)
    try {
      const payload = await apiFetch<TopConsumersResponse>(
        "/plugins/observability/metrics/top?limit=8",
      )
      setTopConsumers(payload)
    } catch (err) {
      setTopConsumersError(err instanceof Error ? err.message : copy.errorFallback)
    } finally {
      setTopConsumersLoading(false)
    }
  }, [copy.errorFallback])

  const runPromqlExplore = useCallback(
    async (
      overrideQuery?: string,
      overrideMode?: PromqlExploreMode,
      overrideRange?: PromqlExploreRange,
    ) => {
      const targetQuery = (overrideQuery ?? promqlQuery).trim()
      const targetMode = overrideMode ?? promqlMode
      const targetRange = overrideRange ?? promqlRange
      if (!targetQuery) {
        setPromqlError(null)
        return
      }
      const reqId = promqlReqRef.current + 1
      promqlReqRef.current = reqId
      setPromqlLoading(true)
      setPromqlError(null)
      try {
        const params = new URLSearchParams({
          query: targetQuery,
          mode: targetMode,
          range: targetRange,
        })
        const payload = await apiFetch<PromqlExploreResponse>(
          `/plugins/observability/metrics/explore?${params.toString()}`,
        )
        if (promqlReqRef.current !== reqId) return
        setPromqlResult(payload)
      } catch (err) {
        if (promqlReqRef.current !== reqId) return
        setPromqlError(err instanceof Error ? err.message : copy.errorFallback)
      } finally {
        if (promqlReqRef.current === reqId) {
          setPromqlLoading(false)
        }
      }
    },
    [copy.errorFallback, promqlMode, promqlQuery, promqlRange],
  )

  const loadScrapeTargets = useCallback(async () => {
    setScrapeTargetsLoading(true)
    setScrapeTargetsError(null)
    try {
      const payload = await apiFetch<ScrapeTargetsResponse>("/plugins/observability/metrics/targets")
      setScrapeTargets(payload)
    } catch (err) {
      setScrapeTargetsError(err instanceof Error ? err.message : copy.errorFallback)
    } finally {
      setScrapeTargetsLoading(false)
    }
  }, [copy.errorFallback])

  const loadFlowMap = useCallback(
    async (overrides?: {
      namespace?: string
      verdict?: FlowVerdictFilter
      hideSystemNoise?: boolean
    }) => {
      const nextNs =
        overrides?.namespace !== undefined ? overrides.namespace : flowNamespaceFilter
      const nextVerdict =
        overrides?.verdict !== undefined ? overrides.verdict : flowVerdictFilter
      const nextHideNoise =
        overrides?.hideSystemNoise !== undefined ? overrides.hideSystemNoise : flowHideSystemNoise

      if (overrides?.namespace !== undefined) setFlowNamespaceFilter(overrides.namespace)
      if (overrides?.verdict !== undefined) setFlowVerdictFilter(overrides.verdict)
      if (overrides?.hideSystemNoise !== undefined) setFlowHideSystemNoise(overrides.hideSystemNoise)

      setFlowMapLoading(true)
      setFlowMapError(null)
      try {
        const params = new URLSearchParams()
        if (nextNs) params.set("namespace", nextNs)
        params.set("verdict", nextVerdict)
        params.set("limit", "1500")
        params.set("hide_system_noise", nextHideNoise ? "true" : "false")
        const payload = await apiFetch<ServiceFlowMapResponse>(
          `/plugins/observability/flows/map?${params.toString()}`,
        )
        setFlowMap(payload)
      } catch (err) {
        setFlowMapError(err instanceof Error ? err.message : copy.errorFallback)
      } finally {
        setFlowMapLoading(false)
      }
    },
    [copy.errorFallback, flowHideSystemNoise, flowNamespaceFilter, flowVerdictFilter],
  )

  const loadTraceServices = useCallback(async () => {
    try {
      const payload = await apiFetch<TraceServicesResponse>("/plugins/observability/traces/services")
      setTraceServices(payload.services ?? [])
    } catch {
      // Service autocomplete is non-blocking.
    }
  }, [])

  const searchTraces = useCallback(
    async (overrideService?: string) => {
      const targetService =
        overrideService !== undefined ? overrideService : traceServiceFilter
      setTracesLoading(true)
      setTracesError(null)
      try {
        const params = new URLSearchParams()
        if (targetService) params.set("service", targetService)
        params.set("status", traceStatusFilter)
        const parsedMin = Number(traceMinDurationMs)
        if (traceMinDurationMs.trim() !== "" && Number.isFinite(parsedMin) && parsedMin >= 0) {
          params.set("min_duration_ms", String(Math.floor(parsedMin)))
        }
        params.set("range", traceRangeFilter)
        params.set("limit", "20")
        const payload = await apiFetch<TraceSearchResponse>(
          `/plugins/observability/traces/search?${params.toString()}`,
        )
        setTracesData(payload)
      } catch (err) {
        setTracesError(err instanceof Error ? err.message : copy.errorFallback)
      } finally {
        setTracesLoading(false)
      }
    },
    [
      copy.errorFallback,
      traceMinDurationMs,
      traceRangeFilter,
      traceServiceFilter,
      traceStatusFilter,
    ],
  )

  const loadTraceDetail = useCallback(
    async (traceId: string) => {
      const reqId = traceDetailReqRef.current + 1
      traceDetailReqRef.current = reqId
      setWaterfallLoading(true)
      setWaterfallError(null)
      try {
        const payload = await apiFetch<TraceDetailResponse>(
          `/plugins/observability/traces/${encodeURIComponent(traceId)}`,
        )
        if (traceDetailReqRef.current !== reqId) return
        setWaterfallTrace(payload)
      } catch (err) {
        if (traceDetailReqRef.current !== reqId) return
        setWaterfallError(err instanceof Error ? err.message : copy.errorFallback)
      } finally {
        if (traceDetailReqRef.current === reqId) {
          setWaterfallLoading(false)
        }
      }
    },
    [copy.errorFallback],
  )

  const inspectTrace = useCallback(
    (traceId: string) => {
      const normalized = traceId.trim()
      if (!normalized) return
      selectTab("traces")
      setDirectTraceId(normalized)
      setWaterfallTraceId(normalized)
      setWaterfallTrace(null)
      setWaterfallError(null)
      setWaterfallOpen(true)
      void loadTraceDetail(normalized)
    },
    [loadTraceDetail, selectTab],
  )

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

  const loadPrometheusRules = useCallback(async () => {
    setRulesLoading(true)
    setRulesError(null)
    try {
      const payload = await apiFetch<PrometheusRulesResponse>("/plugins/observability/alerts/rules")
      setRulesData(payload)
    } catch (err) {
      setRulesError(err instanceof Error ? err.message : copy.errorFallback)
    } finally {
      setRulesLoading(false)
    }
  }, [copy.errorFallback])

  const loadAlertCorrelation = useCallback(
    async (alert: AlertItem) => {
      setTriageLoading(true)
      setTriageError(null)
      try {
        const params = new URLSearchParams()
        if (alert.alertname) params.set("alertname", alert.alertname)
        if (alert.fingerprint) params.set("fingerprint", alert.fingerprint)
        const ns = alert.namespace || alert.labels?.namespace
        if (ns) params.set("namespace", ns)
        const pod = alert.labels?.pod || alert.labels?.pod_name
        if (pod) params.set("pod", pod)
        const jobName =
          alert.labels?.job_name || alert.labels?.cronjob || alert.labels?.deployment
        if (jobName) params.set("job_name", jobName)
        const node =
          alert.labels?.node
          || alert.labels?.nodename
          || alert.labels?.kubernetes_node
          || alert.labels?.host
        if (node) params.set("node", node)
        const rawVmid = alert.labels?.vmid?.trim()
        if (rawVmid && /^\d+$/.test(rawVmid)) params.set("vmid", rawVmid)
        const app =
          alert.labels?.app || alert.labels?.app_kubernetes_io_name || alert.labels?.argocd_app
        if (app) params.set("app", app)
        const payload = await apiFetch<AlertCorrelationResponse>(
          `/plugins/observability/alerts/correlate?${params.toString()}`,
        )
        setTriageData(payload)
      } catch (err) {
        setTriageError(err instanceof Error ? err.message : copy.errorFallback)
      } finally {
        setTriageLoading(false)
      }
    },
    [copy.errorFallback],
  )

  const openTriageSheet = useCallback(
    (alert: AlertItem) => {
      setTriageAlert(alert)
      setTriageData(null)
      setTriageError(null)
      setTriageOpen(true)
      void loadAlertCorrelation(alert)
    },
    [loadAlertCorrelation],
  )

  const loadStatus = useCallback(
    async (bootstrapTabs = true) => {
      setStatusLoading(true)
      setStatusError(null)
      try {
        const payload = await apiFetch<ObservabilityStatusResponse>("/plugins/observability/status")
        setStatus(payload)
        if (bootstrapTabs) {
          if (payload.prometheus.configured) {
            void loadMetrics()
            void loadTopConsumers()
            void runPromqlExplore(promqlQuery, promqlMode, promqlRange)
            void loadScrapeTargets()
            void loadPrometheusRules()
          }
          if (payload.loki.configured) {
            void loadLokiLabels()
            void runLogQuery()
          }
          if (payload.tempo?.configured) {
            void loadTraceServices()
            void searchTraces()
          }
          void loadFlowMap()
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
    },
    [
      copy.errorFallback,
      loadAlerts,
      loadFlowMap,
      loadLokiLabels,
      loadMetrics,
      loadPrometheusRules,
      loadScrapeTargets,
      loadTopConsumers,
      loadTraceServices,
      promqlMode,
      promqlQuery,
      promqlRange,
      runLogQuery,
      runPromqlExplore,
      searchTraces,
    ],
  )

  useEffect(() => {
    void loadStatus(true)
    // Initial status bootstrap only.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const handleRefreshTab = useCallback(async () => {
    const latest = await loadStatus(false)
    const activeStatus = latest ?? status
    if (tab === "metrics" && activeStatus?.prometheus.configured) {
      void loadMetrics()
      void loadTopConsumers()
      if (promqlQuery.trim()) {
        void runPromqlExplore(promqlQuery, promqlMode, promqlRange)
      }
      void loadScrapeTargets()
    } else if (tab === "logs" && activeStatus?.loki.configured) {
      void loadLokiLabels()
      void runLogQuery()
    } else if (tab === "traces") {
      void loadFlowMap()
      if (activeStatus?.tempo?.configured) {
        void loadTraceServices()
        void searchTraces()
      }
    } else if (tab === "alerts") {
      if (activeStatus?.alertmanager.configured) {
        void loadAlerts()
      }
      if (activeStatus?.prometheus.configured) {
        void loadPrometheusRules()
      }
    }
  }, [
    loadAlerts,
    loadFlowMap,
    loadLokiLabels,
    loadMetrics,
    loadPrometheusRules,
    loadScrapeTargets,
    loadStatus,
    loadTopConsumers,
    loadTraceServices,
    promqlMode,
    promqlQuery,
    promqlRange,
    runLogQuery,
    runPromqlExplore,
    searchTraces,
    status,
    tab,
  ])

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

  const jumpToLogsWithFilters = useCallback(
    (nextOverrides: LogsFilterOverrides) => {
      selectTab("logs")
      if (status?.loki.configured) {
        void runLogQuery(nextOverrides)
      } else {
        setNamespaceFilter(nextOverrides.namespace ?? "")
        setAppFilter(nextOverrides.app ?? "")
        setPodFilter(nextOverrides.pod ?? "")
        setLevelFilter(nextOverrides.level ?? "")
        setSearchFilter(nextOverrides.search ?? "")
        setLogBucketStart(nextOverrides.start ?? null)
        setLogBucketEnd(nextOverrides.end ?? null)
      }
    },
    [runLogQuery, selectTab, status?.loki.configured],
  )

  const allAlerts = useMemo(() => alertsData?.alerts ?? [], [alertsData])
  const nonMetaActiveAlertsCount = useMemo(() => {
    if (allAlerts.length > 0) {
      return allAlerts.filter(
        (a) =>
          !isMetaAlert(a)
          && a.state.trim().toLowerCase() === "active"
          && (a.silenced_by ?? []).length === 0,
      ).length
    }
    return alertsData?.firing_count ?? 0
  }, [alertsData?.firing_count, allAlerts])

  const allRules = useMemo(() => rulesData?.rules ?? [], [rulesData])
  const nonMetaFiringRulesCount = useMemo(() => {
    if (allRules.length > 0) {
      return allRules.filter((r) => !isMetaRule(r) && r.state === "firing").length
    }
    return rulesData?.firing_count ?? 0
  }, [allRules, rulesData?.firing_count])

  const alertsTabHasDot = nonMetaActiveAlertsCount > 0 || nonMetaFiringRulesCount > 0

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
    { name: "Tempo", health: status?.tempo ?? { configured: false, healthy: false } },
    { name: "Hubble", health: status?.hubble ?? { configured: false, healthy: false } },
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

      <div className="flex items-center gap-1 overflow-x-auto border-b border-line" role="tablist">
        {(
          [
            { id: "metrics", label: copy.tabMetrics, icon: LineChart, hasDot: false },
            { id: "logs", label: copy.tabLogs, icon: FileSearch, hasDot: false },
            { id: "traces", label: copy.tabTraces, icon: GitBranch, hasDot: false },
            {
              id: "alerts",
              label: copy.tabAlertsRules,
              icon: BellOff,
              hasDot: alertsTabHasDot,
            },
          ] as const
        ).map(({ id, label, icon: Icon, hasDot }) => {
          const active = tab === id
          return (
            <button
              key={id}
              type="button"
              role="tab"
              aria-selected={active}
              onClick={() => selectTab(id)}
              className={`-mb-px inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap border-b-2 px-3 py-2 text-xs font-medium transition-colors ${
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

      {tab === "metrics" ? (
        !status?.prometheus.configured || (metrics && !metrics.configured) ? (
          <StatePanel kind="empty" title={copy.promUnconfiguredTitle} description={copy.promUnconfiguredDesc} />
        ) : (
          <div className="space-y-4">
            {metricsError ? (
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
            )}

            <TopConsumersGrid
              copy={copy}
              data={topConsumers}
              loading={topConsumersLoading}
              error={topConsumersError}
              onRetry={() => void loadTopConsumers()}
            />

            <PromqlExplorerPanel
              copy={copy}
              query={promqlQuery}
              mode={promqlMode}
              range={promqlRange}
              result={promqlResult}
              loading={promqlLoading}
              error={promqlError}
              onQueryChange={setPromqlQuery}
              onModeChange={(nextMode) => {
                setPromqlMode(nextMode)
                if (promqlQuery.trim()) {
                  void runPromqlExplore(promqlQuery, nextMode, promqlRange)
                }
              }}
              onRangeChange={(nextRange) => {
                setPromqlRange(nextRange)
                if (promqlQuery.trim()) {
                  void runPromqlExplore(promqlQuery, promqlMode, nextRange)
                }
              }}
              onExecute={(overrideQuery, overrideMode, overrideRange) => {
                void runPromqlExplore(overrideQuery, overrideMode, overrideRange)
              }}
            />

            <ScrapeTargetsPanel
              copy={copy}
              data={scrapeTargets}
              loading={scrapeTargetsLoading}
              error={scrapeTargetsError}
              onRetry={() => void loadScrapeTargets()}
            />
          </div>
        )
      ) : null}

      {tab === "logs" ? (
        !status?.loki.configured ? (
          <StatePanel kind="empty" title={copy.lokiUnconfiguredTitle} description={copy.lokiUnconfiguredDesc} />
        ) : (
          <LogsExplorerPanel
            copy={copy}
            labelValues={labelValues}
            namespaceFilter={namespaceFilter}
            appFilter={appFilter}
            podFilter={podFilter}
            levelFilter={levelFilter}
            rangeFilter={rangeFilter}
            limitFilter={limitFilter}
            searchFilter={searchFilter}
            excludeNoise={excludeNoise}
            bucketStart={logBucketStart}
            bucketEnd={logBucketEnd}
            logResult={logResult}
            loading={logsLoading}
            error={logsError}
            onNamespaceChange={setNamespaceFilter}
            onAppChange={setAppFilter}
            onPodChange={setPodFilter}
            onLevelChange={setLevelFilter}
            onRangeChange={(nextRange) => {
              setRangeFilter(nextRange)
              setLogBucketStart(null)
              setLogBucketEnd(null)
            }}
            onLimitChange={setLimitFilter}
            onSearchChange={setSearchFilter}
            onExcludeNoiseChange={setExcludeNoise}
            onRunQuery={(overrides) => void runLogQuery(overrides)}
            onInspectTrace={inspectTrace}
          />
        )
      ) : null}

      {tab === "traces" ? (
        <ServiceFlowMapPanel
          copy={copy}
          flowMap={flowMap}
          loading={flowMapLoading}
          error={flowMapError}
          namespaceFilter={flowNamespaceFilter}
          verdictFilter={flowVerdictFilter}
          hideSystemNoise={flowHideSystemNoise}
          onNamespaceChange={(ns) => {
            void loadFlowMap({ namespace: ns })
          }}
          onVerdictFilterChange={(verdict) => {
            void loadFlowMap({ verdict })
          }}
          onHideSystemNoiseChange={(hide) => {
            void loadFlowMap({ hideSystemNoise: hide })
          }}
          onRetry={() => void loadFlowMap()}
          onJumpToLogs={({ namespace, app, pod }) => {
            jumpToLogsWithFilters({
              namespace: namespace ?? "",
              app: pod ? "" : (app ?? ""),
              pod: pod ?? "",
              level: "",
              search: "",
              start: null,
              end: null,
            })
          }}
          tempoConfigured={Boolean(status?.tempo?.configured)}
          traceServices={traceServices}
          traceServiceFilter={traceServiceFilter}
          traceStatusFilter={traceStatusFilter}
          traceMinDurationMs={traceMinDurationMs}
          traceRangeFilter={traceRangeFilter}
          directTraceId={directTraceId}
          tracesData={tracesData}
          tracesLoading={tracesLoading}
          tracesError={tracesError}
          onTraceServiceChange={setTraceServiceFilter}
          onTraceStatusChange={setTraceStatusFilter}
          onTraceMinDurationChange={setTraceMinDurationMs}
          onTraceRangeChange={setTraceRangeFilter}
          onDirectTraceIdChange={setDirectTraceId}
          onSearchTraces={(overrideService) => void searchTraces(overrideService)}
          onInspectTrace={inspectTrace}
        />
      ) : null}

      {tab === "alerts" ? (
        <AlertsAndRulesPanel
          copy={copy}
          alertsConfigured={Boolean(status?.alertmanager.configured)}
          alertsData={alertsData}
          alertsLoading={alertsLoading}
          alertsError={alertsError}
          showMetaAlerts={showMetaAlerts}
          onToggleMetaAlerts={() => setShowMetaAlerts((prev) => !prev)}
          onRetryAlerts={() => void loadAlerts()}
          onOpenTriage={openTriageSheet}
          onOpenSilenceFromAlert={openSilenceFromAlert}
          onOpenBlankSilence={openBlankSilenceSheet}
          onExpireSilence={(silenceId) => void previewExpireSilence(silenceId)}
          rulesConfigured={Boolean(status?.prometheus.configured)}
          rulesData={rulesData}
          rulesLoading={rulesLoading}
          rulesError={rulesError}
          onRetryRules={() => void loadPrometheusRules()}
          onRunRulePromql={(expr) => {
            if (!expr.trim()) return
            setPromqlQuery(expr)
            setPromqlMode("range")
            selectTab("metrics")
            void runPromqlExplore(expr, "range", promqlRange)
          }}
        />
      ) : null}

      <TraceWaterfallSheet
        open={waterfallOpen}
        traceId={waterfallTraceId}
        trace={waterfallTrace}
        loading={waterfallLoading}
        error={waterfallError}
        copy={copy}
        onClose={() => setWaterfallOpen(false)}
        onRetry={() => {
          if (waterfallTraceId) void loadTraceDetail(waterfallTraceId)
        }}
        onViewCorrelatedLogs={({ namespace, pod, traceId }) => {
          setWaterfallOpen(false)
          jumpToLogsWithFilters({
            namespace: namespace ?? "",
            app: "",
            pod: pod ?? "",
            level: "",
            search: traceId,
            start: null,
            end: null,
          })
        }}
      />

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

      <AlertTriageSheet
        open={triageOpen}
        alert={triageAlert}
        readOnly={Boolean(alertsData?.read_only)}
        correlation={triageData}
        loading={triageLoading}
        error={triageError}
        copy={copy}
        onClose={() => setTriageOpen(false)}
        onRetry={() => {
          if (triageAlert) void loadAlertCorrelation(triageAlert)
        }}
        onSilenceAlert={openSilenceFromAlert}
      />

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
