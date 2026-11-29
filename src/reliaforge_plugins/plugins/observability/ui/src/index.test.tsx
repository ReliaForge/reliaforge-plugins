import { fireEvent, render, screen, within } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import plugin from "./index"
import { resetTestSdk } from "./test/setup"
import type {
  AlertsResponse,
  LogQueryResponse,
  MetricsSummaryResponse,
  ObservabilityStatusResponse,
  PrometheusRuleItem,
  PrometheusRulesResponse,
  PromqlExploreResponse,
  ScrapeTargetsResponse,
  ServiceFlowMapResponse,
  TopConsumersResponse,
  TraceDetailResponse,
  TraceSearchResponse,
} from "./types"

const SAMPLE_TRACE_ID = "abcdef0123456789abcdef0123456789"
const SECOND_TRACE_ID = "11112222333344445555666677778888"

function buildFlowMapMock(path = "/plugins/observability/flows/map"): ServiceFlowMapResponse {
  const url = new URL(path, "https://console.example.com")
  const nsFilter = url.searchParams.get("namespace") || ""
  const verdict = url.searchParams.get("verdict") || "all"
  const hideNoise = url.searchParams.get("hide_system_noise") !== "false"

  const allNodes: ServiceFlowMapResponse["nodes"] = [
    {
      id: "ingress/traefik",
      label: "traefik",
      namespace: "ingress",
      workload: "traefik",
      role: "ingress",
      ports: [80, 443],
      total_flows: 120,
      forwarded: 118,
      dropped: 2,
      error: 0,
      anomalies: 2,
      pod_names: ["traefik-gw-0"],
      is_system: false,
    },
    {
      id: "payments/checkout-api",
      label: "checkout-api",
      namespace: "payments",
      workload: "checkout-api",
      role: "service",
      ports: [8080],
      total_flows: 145,
      forwarded: 138,
      dropped: 5,
      error: 2,
      anomalies: 7,
      pod_names: ["checkout-api-1", "checkout-api-2"],
      is_system: false,
    },
    {
      id: "payments/postgres",
      label: "postgres",
      namespace: "payments",
      workload: "postgres",
      role: "external",
      ports: [5432],
      total_flows: 60,
      forwarded: 55,
      dropped: 5,
      error: 0,
      anomalies: 5,
      pod_names: ["postgres-0"],
      is_system: false,
    },
  ]

  const allEdges: ServiceFlowMapResponse["edges"] = [
    {
      id: "edge-ingress-checkout",
      source: "ingress/traefik",
      target: "payments/checkout-api",
      protocol: "TCP",
      ports: [8080],
      total_flows: 120,
      forwarded: 118,
      dropped: 0,
      error: 2,
      anomalies: 2,
      health: "warning",
      top_drop_reason: null,
      l7_protocols: ["HTTP"],
    },
    {
      id: "edge-checkout-pg",
      source: "payments/checkout-api",
      target: "payments/postgres",
      protocol: "TCP",
      ports: [5432],
      total_flows: 60,
      forwarded: 55,
      dropped: 5,
      error: 0,
      anomalies: 5,
      health: "dropped",
      top_drop_reason: "POLICY_DENIED",
      l7_protocols: [],
    },
  ]

  const allFlows: ServiceFlowMapResponse["recent_flows"] = [
    {
      id: "flow-1",
      timestamp: "2026-11-27T12:00:01.100Z",
      source_id: "ingress/traefik",
      source_label: "traefik",
      source_namespace: "ingress",
      source_pod: "traefik-gw-0",
      dest_id: "payments/checkout-api",
      dest_label: "checkout-api",
      dest_namespace: "payments",
      dest_pod: "checkout-api-1",
      dest_port: 8080,
      protocol: "TCP",
      tcp_flags: ["ACK", "PSH"],
      verdict: "FORWARDED",
      drop_reason: null,
      l7_summary: "POST /checkout -> 200",
      is_anomaly: false,
      is_system_noise: false,
    },
    {
      id: "flow-2",
      timestamp: "2026-11-27T12:00:02.250Z",
      source_id: "payments/checkout-api",
      source_label: "checkout-api",
      source_namespace: "payments",
      source_pod: "checkout-api-1",
      dest_id: "payments/postgres",
      dest_label: "postgres",
      dest_namespace: "payments",
      dest_pod: "postgres-0",
      dest_port: 5432,
      protocol: "TCP",
      tcp_flags: ["SYN"],
      verdict: "DROPPED",
      drop_reason: "POLICY_DENIED",
      l7_summary: null,
      is_anomaly: true,
      is_system_noise: false,
    },
  ]

  const nodes = nsFilter ? allNodes.filter((n) => n.namespace === nsFilter) : allNodes
  const nodeIds = new Set(nodes.map((n) => n.id))
  const edges = allEdges.filter(
    (e) =>
      nodeIds.has(e.source)
      && nodeIds.has(e.target)
      && (verdict !== "anomaly" || e.anomalies > 0),
  )
  const recent_flows = allFlows.filter(
    (f) =>
      (!nsFilter || f.source_namespace === nsFilter || f.dest_namespace === nsFilter)
      && (verdict !== "anomaly" || f.is_anomaly),
  )

  return {
    configured: true,
    source: "hubble",
    namespaces: ["ingress", "payments"],
    summary: {
      total_flows: 180,
      forwarded: 173,
      dropped: 5,
      error: 2,
      anomalies: 7,
      services_count: nodes.length,
      edges_count: edges.length,
      hidden_noise_flows: hideNoise ? 42 : 0,
    },
    nodes,
    edges,
    recent_flows,
    error: null,
  }
}

function buildTopConsumersMock(): TopConsumersResponse {
  return {
    configured: true,
    limit: 8,
    memory_pods: [
      {
        rank: 1,
        namespace: "payments",
        target: "checkout-api-1",
        value: 512,
        display_value: "512 MiB",
        bar_ratio: 1.0,
      },
    ],
    cpu_pods: [
      {
        rank: 1,
        namespace: "payments",
        target: "worker-0",
        value: 0.64,
        display_value: "640m",
        bar_ratio: 1.0,
      },
    ],
    pod_restarts_24h: [
      {
        rank: 1,
        namespace: "default",
        target: "web-1",
        value: 3,
        display_value: "3",
        bar_ratio: 1.0,
      },
      {
        rank: 2,
        namespace: "payments",
        target: "crasher-0",
        value: 12,
        display_value: "12",
        bar_ratio: 0.9,
      },
    ],
    filesystem_usage: [
      {
        rank: 1,
        namespace: "node-1",
        target: "/var/lib/containerd",
        value: 92,
        display_value: "92.0%",
        bar_ratio: 0.92,
      },
      {
        rank: 2,
        namespace: "node-2",
        target: "/var/log",
        value: 82,
        display_value: "82.0%",
        bar_ratio: 0.82,
      },
    ],
  }
}

function buildPromqlExploreMock(path: string): PromqlExploreResponse {
  const url = new URL(path, "https://console.example.com")
  const query = url.searchParams.get("query") || ""
  const mode = (url.searchParams.get("mode") || "range") as "range" | "instant"
  const range = url.searchParams.get("range") || "1h"
  const seriesName = query.includes("http_requests_total")
    ? "series"
    : query.includes("up")
      ? 'up{job="api"}'
      : 'node_cpu{mode="user"}'
  return {
    configured: true,
    query,
    mode,
    range,
    result_type: mode === "instant" ? "vector" : "matrix",
    duration_ms: 14.2,
    truncated: false,
    series: [
      {
        name: seriesName,
        labels: { job: "api" },
        points:
          mode === "range"
            ? [
                { time: 1732700000, value: 12.4 },
                { time: 1732700060, value: 24.8 },
              ]
            : [],
        instant_value: mode === "instant" ? 4 : null,
        min_value: 12.4,
        max_value: 24.8,
        last_value: 24.8,
      },
    ],
  }
}

function buildScrapeTargetsMock(): ScrapeTargetsResponse {
  return {
    configured: true,
    total: 2,
    up: 1,
    down: 1,
    targets: [
      {
        job: "kubelet",
        instance: "node-1:10250",
        endpoint: "https://metrics.example.com/kubelet",
        state: "up",
        last_scrape_duration_ms: 11.4,
        last_error: "",
      },
      {
        job: "payments-api",
        instance: "api-1:8080",
        endpoint: "https://metrics.example.com/payments",
        state: "down",
        last_scrape_duration_ms: 0,
        last_error: "connection refused",
      },
    ],
  }
}

function buildPrometheusRulesMock(): PrometheusRulesResponse {
  return {
    configured: true,
    groups_count: 2,
    firing_count: 1,
    pending_count: 1,
    healthy_count: 1,
    recording_count: 1,
    meta_firing_count: 1,
    rules: [
      {
        group: "k8s-alerts",
        name: "HighPodRestarts",
        kind: "alerting",
        state: "firing",
        severity: "critical",
        duration_seconds: 300,
        active_count: 2,
        expr: "increase(kube_pod_container_status_restarts_total[1h]) > 3",
        summary: "Pod restarts above threshold",
        health: "ok",
        evaluation_ms: 6.4,
        is_meta: false,
      },
      {
        group: "k8s-alerts",
        name: "SlowCheckout",
        kind: "alerting",
        state: "pending",
        severity: "warning",
        duration_seconds: 120,
        active_count: 1,
        expr: "histogram_quantile(0.95, rate(http_request_duration_seconds_bucket[5m])) > 1",
        summary: "Checkout p95 above 1s",
        health: "ok",
        evaluation_ms: 8.1,
        is_meta: false,
      },
      {
        group: "k8s-alerts",
        name: "NodeDown",
        kind: "alerting",
        state: "inactive",
        severity: "critical",
        duration_seconds: 60,
        active_count: 0,
        expr: "up == 0",
        summary: "Node unreachable",
        health: "ok",
        evaluation_ms: 2.0,
        is_meta: false,
      },
      {
        group: "k8s-recording",
        name: "job:http_requests:rate5m",
        kind: "recording",
        state: "recording",
        severity: "",
        duration_seconds: 0,
        active_count: 0,
        expr: "sum by (job) (rate(http_requests_total[5m]))",
        summary: "",
        health: "ok",
        evaluation_ms: 3.5,
        is_meta: false,
      },
      {
        group: "general.rules",
        name: "Watchdog",
        kind: "alerting",
        state: "firing",
        severity: "none",
        duration_seconds: 0,
        active_count: 1,
        expr: "vector(1)",
        summary: "Deadmans switch heartbeat",
        health: "ok",
        evaluation_ms: 0.4,
        is_meta: true,
      },
    ],
  }
}

function buildDefaultLogsMock(): LogQueryResponse {
  const t1 = Math.floor(Date.parse("2026-11-27T12:00:00Z") / 1000)
  const t2 = Math.floor(Date.parse("2026-11-27T12:05:00Z") / 1000)
  return {
    query: '{namespace="default"} |= "timeout"',
    volume_buckets: [
      { timestamp: t1, end_timestamp: t2, total: 2, error: 1, warn: 0, info: 1 },
      { timestamp: t2, end_timestamp: t2 + 300, total: 1, error: 0, warn: 1, info: 0 },
    ],
    entries: [
      {
        timestamp: "2026-11-27T12:00:10Z",
        line: `upstream timeout order_id=991 trace_id=${SAMPLE_TRACE_ID}`,
        labels: { namespace: "default", pod: "web-1", app: "web", detected_level: "error" },
        level: "error",
        trace_id: SAMPLE_TRACE_ID,
      },
      {
        timestamp: "2026-11-27T12:05:10Z",
        line: '{"msg":"cache warm","tenant":"alpha"}',
        labels: { namespace: "monitoring", pod: "prom-0", app: "prometheus" },
        level: "warn",
        trace_id: null,
      },
    ],
  }
}

function buildTracesSearchMock(): TraceSearchResponse {
  return {
    configured: true,
    traces: [
      {
        trace_id: SAMPLE_TRACE_ID,
        root_service: "api-gateway",
        root_operation: "POST /checkout",
        start_time: "2026-11-27T12:00:00Z",
        duration_ms: 142.5,
        span_count: 2,
        error_count: 1,
      },
      {
        trace_id: SECOND_TRACE_ID,
        root_service: "catalog",
        root_operation: "GET /items",
        start_time: "2026-11-27T11:55:00Z",
        duration_ms: 18.2,
        span_count: 1,
        error_count: 0,
      },
    ],
  }
}

function buildTraceDetailMock(traceId: string): TraceDetailResponse {
  return {
    trace_id: traceId,
    start_time: "2026-11-27T12:00:00Z",
    duration_ms: 142.5,
    span_count: 3,
    error_count: 1,
    services: ["api-gateway", "payments"],
    spans: [
      {
        span_id: "span-root-01",
        parent_span_id: null,
        depth: 0,
        service_name: "api-gateway",
        operation_name: "POST /checkout",
        start_offset_ms: 0,
        duration_ms: 142.5,
        status: "ok",
        status_message: "",
        attributes: { "http.method": "POST", "http.route": "/checkout" },
        k8s_namespace: "edge",
        k8s_pod: "gateway-0",
      },
      {
        span_id: "span-pay-02",
        parent_span_id: "span-root-01",
        depth: 1,
        service_name: "payments",
        operation_name: "AuthorizeCard",
        start_offset_ms: 15,
        duration_ms: 98.4,
        status: "error",
        status_message: "upstream timeout",
        attributes: { "rpc.system": "grpc", "db.system": "postgresql" },
        k8s_namespace: "payments",
        k8s_pod: "checkout-api-1",
      },
      {
        span_id: "span-pay-03",
        parent_span_id: "span-root-01",
        depth: 1,
        service_name: "payments",
        operation_name: "AuditEmit",
        start_offset_ms: 120,
        duration_ms: 8.2,
        status: "unset",
        status_message: "",
        attributes: {},
        k8s_namespace: "payments",
        k8s_pod: "checkout-api-1",
      },
    ],
  }
}

interface MockConfig {
  status: ObservabilityStatusResponse
  metrics?: MetricsSummaryResponse
  topConsumers?: TopConsumersResponse
  targets?: ScrapeTargetsResponse
  rules?: PrometheusRulesResponse
  alerts?: AlertsResponse
  flowMap?: ServiceFlowMapResponse | ((path: string) => ServiceFlowMapResponse)
  logs?: LogQueryResponse | ((path: string) => LogQueryResponse)
  traces?: TraceSearchResponse | ((path: string) => TraceSearchResponse)
  traceDetail?: (traceId: string) => TraceDetailResponse
  extra?: (path: string, options?: { method?: string }) => unknown
}

function createMockApiFetch(config: MockConfig) {
  return vi.fn(async (path: string, options?: { method?: string }) => {
    if (config.extra) {
      const handled = config.extra(path, options)
      if (handled !== undefined) return handled
    }
    if (path === "/plugins/observability/status") return config.status
    if (path === "/plugins/observability/metrics/summary") {
      return (
        config.metrics ?? {
          configured: true,
          cards: [
            {
              id: "node_cpu",
              label: "Node CPU",
              value: "6.2%",
              tone: "healthy",
              series: [
                { time: 1732700000, value: 5.1 },
                { time: 1732700060, value: 6.2 },
              ],
            },
            {
              id: "pod_restarts",
              label: "Pod Restarts (1h)",
              value: "3",
              tone: "warning",
              series: [{ time: 1732700000, value: 3 }],
            },
          ],
        }
      )
    }
    if (path.startsWith("/plugins/observability/metrics/top")) {
      return config.topConsumers ?? buildTopConsumersMock()
    }
    if (path.startsWith("/plugins/observability/metrics/explore")) {
      return buildPromqlExploreMock(path)
    }
    if (path === "/plugins/observability/metrics/targets") {
      return config.targets ?? buildScrapeTargetsMock()
    }
    if (path.startsWith("/plugins/observability/flows/map")) {
      return typeof config.flowMap === "function"
        ? config.flowMap(path)
        : (config.flowMap ?? buildFlowMapMock(path))
    }
    if (path === "/plugins/observability/logs/labels") {
      return { labels: ["namespace", "app", "pod"] }
    }
    if (path.startsWith("/plugins/observability/logs/label/")) {
      return { label: "namespace", values: ["default", "monitoring", "payments"] }
    }
    if (path.startsWith("/plugins/observability/logs/query")) {
      return typeof config.logs === "function"
        ? config.logs(path)
        : (config.logs ?? buildDefaultLogsMock())
    }
    if (path === "/plugins/observability/traces/services") {
      return { configured: true, services: ["api-gateway", "checkout-api", "catalog"] }
    }
    if (path.startsWith("/plugins/observability/traces/search")) {
      return typeof config.traces === "function"
        ? config.traces(path)
        : (config.traces ?? buildTracesSearchMock())
    }
    if (path.startsWith("/plugins/observability/traces/")) {
      const id = decodeURIComponent(path.replace("/plugins/observability/traces/", ""))
      return config.traceDetail ? config.traceDetail(id) : buildTraceDetailMock(id)
    }
    if (path === "/plugins/observability/alerts/rules") {
      return config.rules ?? buildPrometheusRulesMock()
    }
    if (path === "/plugins/observability/alerts") {
      return (
        config.alerts ?? {
          configured: true,
          read_only: false,
          firing_count: 1,
          silenced_count: 0,
          inhibited_count: 0,
          meta_count: 1,
          alerts: [
            {
              fingerprint: "fp-001",
              alertname: "KubePodCrashLooping",
              severity: "warning",
              namespace: "default",
              state: "active",
              summary: "Pod restarting",
              starts_at: "2026-11-27T11:00:00Z",
              labels: { pod: "web-1" },
              is_meta: false,
              silenced_by: [],
              inhibited_by: [],
            },
            {
              fingerprint: "fp-meta",
              alertname: "Watchdog",
              severity: "none",
              namespace: "",
              state: "active",
              summary: "Deadmans switch",
              starts_at: "2026-11-27T11:00:00Z",
              labels: {},
              is_meta: true,
              silenced_by: [],
              inhibited_by: [],
            },
          ],
          silences: [],
        }
      )
    }
    throw new Error(`Unexpected path: ${path}`)
  })
}

describe("observability plugin UI", () => {
  beforeEach(() => {
    resetTestSdk()
    try {
      window.history.replaceState(null, "", "/")
    } catch {
      // Ignore if running in non-HTTP environment
    }
  })

  it("exports valid v1 plugin descriptor with meta", () => {
    expect(plugin.apiVersion).toBe("v1")
    expect(plugin.id).toBe("observability")
    expect(plugin.meta?.name).toBe("Observability")
    expect(plugin.meta?.nameZh).toBe("可观测性")
    expect(plugin.routes).toHaveLength(1)
  })

  it("renders all 5 header connectors, defaults to Metrics without DiagnosticPromqlPanel duplication, and supports Logs & Alerts flows", async () => {
    const apiFetch = createMockApiFetch({
      status: {
        prometheus: { configured: true, healthy: true },
        loki: { configured: true, healthy: true },
        tempo: { configured: true, healthy: true },
        hubble: { configured: true, healthy: true },
        alertmanager: { configured: true, healthy: true },
        links: [{ label: "Grafana", href: "https://grafana.example.com" }],
      },
      extra: (path, options) => {
        if (path === "/plugins/observability/silences/preview" && options?.method === "POST") {
          return {
            token: "example-token-placeholder",
            action_id: "create_silence",
            target: "KubePodCrashLooping",
            risk: "reversible",
            summary: "Create 60m silence for KubePodCrashLooping",
            warnings: [],
            expires_at: "2026-11-27T12:10:00Z",
          }
        }
        if (path === "/plugins/observability/silences/execute" && options?.method === "POST") {
          return {
            audit_id: "aud-0003",
            action_id: "create_silence",
            target: "KubePodCrashLooping",
            status: "succeeded",
            message: "Silence created",
            details: {},
          }
        }
        return undefined
      },
    })
    resetTestSdk({ apiFetch })

    const Page = plugin.routes![0].element
    render(<Page pluginId="observability" />)

    // All 5 connector pills visible
    const connectors = await screen.findByTestId("observability-connectors")
    expect(connectors).toHaveTextContent("Prometheus")
    expect(connectors).toHaveTextContent("Loki")
    expect(connectors).toHaveTextContent("Tempo")
    expect(connectors).toHaveTextContent("Hubble")
    expect(connectors).toHaveTextContent("Alertmanager")

    // Tabs in exact order and Metrics selected by default
    const tabs = screen.getAllByRole("tab")
    expect(tabs.map((el) => el.textContent)).toEqual([
      "Metrics",
      "Logs",
      "Service Map",
      "Alerts & Rules",
    ])
    expect(tabs[0]).toHaveAttribute("aria-selected", "true")

    // No duplicate DiagnosticPromqlPanel
    const metricsGrid = await screen.findByTestId("metrics-cards-grid")
    expect(metricsGrid).toHaveTextContent("6.2%")
    expect(screen.queryByTestId("metrics-diagnostics-panel")).toBeNull()

    // TopConsumersGrid: #1 healthy memory/cpu consumers use bg-accent (NOT bg-danger), fs >= 90 uses bg-danger
    const topGrid = await screen.findByTestId("top-consumers-grid")
    const memCard = within(topGrid).getByTestId("top-consumers-card-memory_pods")
    const memBar = memCard.querySelector("[data-consumer-bar] > div")
    expect(memBar?.className).toContain("bg-accent")
    expect(memBar?.className).not.toContain("bg-danger")
    expect(memCard.querySelector('a[href="/p/kubernetes?tab=pods&ns=payments&q=checkout-api-1"]')).not.toBeNull()

    const restartCard = within(topGrid).getByTestId("top-consumers-card-pod_restarts_24h")
    const restartBars = restartCard.querySelectorAll("[data-consumer-bar] > div")
    expect(restartBars[0]?.className).toContain("bg-accent")
    expect(restartBars[1]?.className).toContain("bg-danger")

    const fsCard = within(topGrid).getByTestId("top-consumers-card-filesystem_usage")
    const fsBars = fsCard.querySelectorAll("[data-consumer-bar] > div")
    expect(fsBars[0]?.className).toContain("bg-danger")
    expect(fsBars[1]?.className).toContain("bg-warning")

    // PromqlExplorerPanel has merged presets + real HTTP request rate + never literal "series" + fixed readout above chart
    const explorePanel = await screen.findByTestId("promql-explorer-panel")
    expect(within(explorePanel).getByTestId("promql-preset-cpu_throttling")).toBeInTheDocument()
    expect(within(explorePanel).getByTestId("promql-preset-disk_io")).toBeInTheDocument()
    expect(within(explorePanel).getByTestId("promql-preset-network_errors")).toBeInTheDocument()
    expect(within(explorePanel).getByTestId("promql-chart-hover-readout")).toBeInTheDocument()

    fireEvent.click(within(explorePanel).getByTestId("promql-preset-http"))
    expect(within(explorePanel).getByTestId("promql-query-input")).toHaveValue(
      "sum(rate(http_requests_total[5m])) or sum(rate(traefik_service_requests_total[5m])) or sum(rate(nginx_ingress_controller_requests[5m])) or sum(rate(envoy_http_downstream_rq_total[5m]))",
    )
    const summaryTable = await within(explorePanel).findByTestId("promql-range-summary-table")
    expect(summaryTable).toHaveTextContent("HTTP Request Rate")
    expect(summaryTable).not.toHaveTextContent(/^series$/i)

    fireEvent.click(within(explorePanel).getByTestId("promql-mode-instant"))
    expect(await within(explorePanel).findByTestId("promql-instant-table")).toHaveTextContent("4")
    fireEvent.click(within(explorePanel).getByTestId("promql-mode-range"))
    expect(await within(explorePanel).findByTestId("promql-range-chart")).toBeInTheDocument()

    // ScrapeTargetsPanel
    const targetsPanel = await screen.findByTestId("scrape-targets-panel")
    expect(targetsPanel).toHaveTextContent("1/2 up · 1 down")
    fireEvent.click(within(targetsPanel).getByTestId("targets-filter-down"))
    expect(within(targetsPanel).getByTestId("scrape-targets-table")).toHaveTextContent("payments-api")
    expect(within(targetsPanel).getByTestId("scrape-targets-table")).not.toHaveTextContent("kubelet")

    // Switch to Logs tab
    fireEvent.click(screen.getByRole("tab", { name: "Logs" }))
    expect(await screen.findByTestId("generated-logql")).toHaveTextContent(
      '{namespace="default"} |= "timeout"',
    )
    expect(screen.getByTestId("log-viewer")).toHaveTextContent("upstream timeout")

    // Switch to Alerts & Rules tab
    fireEvent.click(screen.getByRole("tab", { name: "Alerts & Rules" }))
    const alertsTable = await screen.findByTestId("alerts-table")
    expect(alertsTable).toHaveTextContent("KubePodCrashLooping")
    expect(alertsTable).not.toHaveTextContent("Watchdog")

    fireEvent.click(screen.getByTestId("alerts-toggle-heartbeat"))
    expect(screen.getByTestId("alerts-table")).toHaveTextContent("Watchdog")

    const silenceButtons = screen.getAllByRole("button", { name: "Silence" })
    fireEvent.click(silenceButtons[0])
    const sheet = await screen.findByTestId("create-silence-sheet")
    fireEvent.click(screen.getByText("Add matcher"))
    fireEvent.change(screen.getByLabelText("Label 3"), { target: { value: "severity" } })
    fireEvent.click(screen.getByText("Preview Silence"))
    expect(await screen.findByRole("alert")).toHaveTextContent("Every matcher row")

    fireEvent.change(screen.getByLabelText("Value 3"), { target: { value: "warning" } })
    fireEvent.click(screen.getByText("Preview Silence"))
    const confirmDialog = await screen.findByTestId("confirm-action-dialog")
    expect(confirmDialog).toHaveTextContent("Create 60m silence for KubePodCrashLooping")

    const beforeRefreshCalls = apiFetch.mock.calls.filter(
      ([p]) => String(p) === "/plugins/observability/alerts",
    ).length
    fireEvent.click(within(confirmDialog).getByRole("button", { name: "Cancel" }))
    fireEvent.click(within(sheet).getByRole("button", { name: "Close" }))
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }))
    await screen.findByTestId("alerts-table")
    const afterRefreshCalls = apiFetch.mock.calls.filter(
      ([p]) => String(p) === "/plugins/observability/alerts",
    ).length
    expect(afterRefreshCalls - beforeRefreshCalls).toBe(1)
  })

  it("supports Hubble eBPF Service Flow Map, node/edge selection, 1-click pod logs jump, and fallback/unconfigured states", async () => {
    const apiFetch = createMockApiFetch({
      status: {
        prometheus: { configured: false, healthy: false },
        loki: { configured: true, healthy: true },
        tempo: { configured: true, healthy: true },
        hubble: { configured: true, healthy: true },
        alertmanager: { configured: false, healthy: false },
        links: [],
      },
      logs: (path) => {
        const url = new URL(path, "https://console.example.com")
        const ns = url.searchParams.get("namespace") || ""
        const pod = url.searchParams.get("pod") || ""
        return {
          query: `{namespace="${ns}", pod="${pod}"}`,
          entries: [
            {
              timestamp: "2026-11-27T12:01:00Z",
              line: "db connection refused on port 5432",
              labels: { namespace: ns || "payments", pod: pod || "checkout-api-1" },
              level: "error",
              trace_id: null,
            },
          ],
        }
      },
    })
    resetTestSdk({ apiFetch })

    const Page = plugin.routes![0].element
    render(<Page pluginId="observability" />)

    fireEvent.click(await screen.findByRole("tab", { name: "Service Map" }))
    const flowPanel = await screen.findByTestId("service-flow-map-panel")
    expect(within(flowPanel).getByTestId("flow-source-badge")).toHaveTextContent("Hubble eBPF")
    expect(within(flowPanel).getByTestId("flow-node-ingress/traefik")).toBeInTheDocument()
    expect(within(flowPanel).getByTestId("flow-node-payments/checkout-api")).toBeInTheDocument()
    expect(within(flowPanel).getByTestId("flow-node-payments/postgres")).toBeInTheDocument()

    // Toggle Hide system noise OFF and Dropped & Errors Only ON
    fireEvent.click(within(flowPanel).getByTestId("flow-hide-noise-pill"))
    expect(
      apiFetch.mock.calls.some(
        ([p]) =>
          typeof p === "string"
          && p.startsWith("/plugins/observability/flows/map")
          && p.includes("hide_system_noise=false"),
      ),
    ).toBe(true)

    fireEvent.click(within(flowPanel).getByTestId("flow-anomalies-pill"))
    expect(
      apiFetch.mock.calls.some(
        ([p]) =>
          typeof p === "string"
          && p.startsWith("/plugins/observability/flows/map")
          && p.includes("verdict=anomaly"),
      ),
    ).toBe(true)
    fireEvent.click(within(flowPanel).getByTestId("flow-anomalies-pill"))

    // Click edge -> filters flow records to that edge
    fireEvent.click(within(flowPanel).getByTestId("flow-edge-pill-edge-checkout-pg"))
    const recordsTable = await within(flowPanel).findByTestId("flow-records-table")
    expect(recordsTable).toHaveTextContent("POLICY_DENIED")
    expect(recordsTable).not.toHaveTextContent("POST /checkout -> 200")

    // Click Node -> inspects node, switches to Traces tab pre-filtered, and jumps to Pod Logs
    fireEvent.click(within(flowPanel).getByTestId("flow-node-payments/checkout-api"))
    fireEvent.click(within(flowPanel).getByTestId("flow-inspector-tab-traces"))
    expect(await within(flowPanel).findByTestId("traces-panel")).toBeInTheDocument()
    expect(
      apiFetch.mock.calls.some(
        ([p]) =>
          typeof p === "string"
          && p.startsWith("/plugins/observability/traces/search")
          && p.includes("service=checkout-api"),
      ),
    ).toBe(true)

    fireEvent.click(within(flowPanel).getByTestId("flow-inspector-tab-logs"))
    const logsTab = await within(flowPanel).findByTestId("flow-inspector-logs")
    const podBtns = within(logsTab).getAllByRole("button", { name: "Open Pod Logs" })
    fireEvent.click(podBtns[1])

    // Jumped straight to Logs tab with namespace & pod pre-filled and queried Loki
    expect(screen.getByRole("tab", { name: "Logs" })).toHaveAttribute("aria-selected", "true")
    expect(screen.getByLabelText("Namespace")).toHaveValue("payments")
    expect(screen.getByLabelText("Pod")).toHaveValue("checkout-api-1")
    expect(await screen.findByTestId("generated-logql")).toHaveTextContent(
      '{namespace="payments", pod="checkout-api-1"}',
    )
  })

  it("renders K8s + Tempo fallback badge and unconfigured Hubble relay hint cleanly", async () => {
    const apiFetchFallback = createMockApiFetch({
      status: {
        prometheus: { configured: false, healthy: false },
        loki: { configured: false, healthy: false },
        tempo: { configured: true, healthy: true },
        hubble: { configured: false, healthy: false },
        alertmanager: { configured: false, healthy: false },
        links: [],
      },
      flowMap: {
        ...buildFlowMapMock(),
        source: "k8s_tempo",
      },
    })
    resetTestSdk({ apiFetch: apiFetchFallback })

    const Page = plugin.routes![0].element
    const { unmount } = render(<Page pluginId="observability" />)
    fireEvent.click(await screen.findByRole("tab", { name: "Service Map" }))
    expect(await screen.findByTestId("flow-source-badge")).toHaveTextContent("K8s + Tempo")
    unmount()

    const apiFetchNone = createMockApiFetch({
      status: {
        prometheus: { configured: false, healthy: false },
        loki: { configured: false, healthy: false },
        tempo: { configured: false, healthy: false },
        hubble: { configured: false, healthy: false },
        alertmanager: { configured: false, healthy: false },
        links: [],
      },
      flowMap: {
        configured: false,
        source: "none",
        namespaces: [],
        summary: {
          total_flows: 0,
          forwarded: 0,
          dropped: 0,
          error: 0,
          anomalies: 0,
          services_count: 0,
          edges_count: 0,
          hidden_noise_flows: 0,
        },
        nodes: [],
        edges: [],
        recent_flows: [],
        error: null,
      },
    })
    resetTestSdk({ apiFetch: apiFetchNone })
    render(<Page pluginId="observability" />)
    fireEvent.click(await screen.findByRole("tab", { name: "Service Map" }))
    expect(await screen.findByTestId("empty-state")).toHaveTextContent(
      "RELIAFORGE_OBSERVABILITY_HUBBLE_RELAY_URL=hubble-relay.kube-system.svc:80",
    )
  })

  it("supports Logs quick pills, histogram bucket start/end Loki re-query, detected_level single-plus Filter chip, and trace pill jump", async () => {
    const apiFetch = createMockApiFetch({
      status: {
        prometheus: { configured: false, healthy: false },
        loki: { configured: true, healthy: true },
        tempo: { configured: true, healthy: true },
        hubble: { configured: false, healthy: false },
        alertmanager: { configured: false, healthy: false },
        links: [],
      },
      logs: (path) => {
        const url = new URL(path, "https://console.example.com")
        const pod = url.searchParams.get("pod")
        const start = url.searchParams.get("start")
        const end = url.searchParams.get("end")
        const base = buildDefaultLogsMock()
        if (start && end) {
          return {
            query: `{namespace="default"} [${start}-${end}]`,
            volume_buckets: base.volume_buckets,
            entries: [base.entries[1]],
          }
        }
        if (pod === "web-1") {
          return {
            query: `{namespace="default", pod="web-1"}`,
            volume_buckets: base.volume_buckets?.slice(0, 1),
            entries: [base.entries[0]],
          }
        }
        return base
      },
    })
    resetTestSdk({ apiFetch })

    const Page = plugin.routes![0].element
    render(<Page pluginId="observability" />)

    fireEvent.click(await screen.findByRole("tab", { name: "Logs" }))

    // 1-click Errors & Warnings + Hide Probes & 200 pills
    fireEvent.click(await screen.findByTestId("logs-pill-errors-warnings"))
    expect(
      apiFetch.mock.calls.some(
        ([p]) =>
          typeof p === "string"
          && p.startsWith("/plugins/observability/logs/query")
          && p.includes("level=errors_warnings"),
      ),
    ).toBe(true)

    fireEvent.click(screen.getByTestId("logs-pill-exclude-noise"))
    expect(
      apiFetch.mock.calls.some(
        ([p]) =>
          typeof p === "string"
          && p.startsWith("/plugins/observability/logs/query")
          && p.includes("exclude_noise=true"),
      ),
    ).toBe(true)

    // Click second histogram bucket -> genuinely calls /logs/query with start & end
    const histogram = await screen.findByTestId("log-volume-histogram")
    const bucketButtons = within(histogram).getAllByRole("button")
    fireEvent.click(bucketButtons[1])

    const logViewer = await screen.findByTestId("log-viewer")
    expect(logViewer).toHaveTextContent("cache warm")
    expect(logViewer).not.toHaveTextContent("upstream timeout")
    expect(
      apiFetch.mock.calls.some(
        ([p]) =>
          typeof p === "string"
          && p.startsWith("/plugins/observability/logs/query")
          && p.includes("start=")
          && p.includes("end="),
      ),
    ).toBe(true)

    // Clear bucket filter restores both lines and re-queries without start/end
    fireEvent.click(within(histogram).getByRole("button", { name: "Clear bucket filter" }))
    await screen.findByText(/upstream timeout/i)

    // Expand first log row and verify detected_level has single-plus Filter button (never "+ + Filter")
    fireEvent.click(within(logViewer).getByRole("button", { name: /upstream timeout/i }))
    const details = await screen.findByTestId("log-row-details")
    expect(details).toHaveTextContent("detected_level=")
    expect(details).not.toHaveTextContent("+ + Filter")

    const filterBtns = within(details).getAllByRole("button", { name: "Filter" })
    // Filter buttons order: namespace, pod, detected_level, order_id, trace_id
    fireEvent.click(filterBtns[2])
    await screen.findByTestId("generated-logql")
    expect(
      apiFetch.mock.calls.some(
        ([calledPath]) =>
          typeof calledPath === "string"
          && calledPath.startsWith("/plugins/observability/logs/query")
          && calledPath.includes("level=error"),
      ),
    ).toBe(true)

    fireEvent.click(within(logViewer).getByRole("button", { name: /upstream timeout/i }))
    const detailsAgain = await screen.findByTestId("log-row-details")
    fireEvent.click(within(detailsAgain).getAllByRole("button", { name: "Filter" })[1])
    await screen.findByTestId("generated-logql")
    expect(
      apiFetch.mock.calls.some(
        ([calledPath]) =>
          typeof calledPath === "string"
          && calledPath.startsWith("/plugins/observability/logs/query")
          && calledPath.includes("pod=web-1"),
      ),
    ).toBe(true)

    // Click log-trace-pill -> opens TraceWaterfallSheet
    const tracePill = await within(screen.getByTestId("log-viewer")).findByTestId("log-trace-pill")
    fireEvent.click(tracePill)

    expect(screen.getByRole("tab", { name: "Service Map" })).toHaveAttribute("aria-selected", "true")
    const waterfallSheet = await screen.findByTestId("trace-waterfall-sheet")
    expect(await within(waterfallSheet).findByTestId("trace-waterfall-grid")).toHaveTextContent(
      "AuthorizeCard",
    )
  })

  it("honors ?tab=alerts deep-link, hides Watchdog meta alerts/rules, sorts active before inhibited/silenced, and paginates >50 rules", async () => {
    window.history.replaceState(null, "", "/?tab=alerts")

    const manyRules: PrometheusRuleItem[] = Array.from({ length: 65 }, (_, i) => ({
      group: "bulk-group",
      name: `BulkRule_${String(i + 1).padStart(2, "0")}`,
      kind: "alerting",
      state: "inactive",
      severity: "warning",
      duration_seconds: 60,
      active_count: 0,
      expr: `up == ${i}`,
      summary: "Bulk rule",
      health: "ok",
      evaluation_ms: 1.0,
      is_meta: false,
    }))
    manyRules.push({
      group: "general.rules",
      name: "Watchdog",
      kind: "alerting",
      state: "firing",
      severity: "none",
      duration_seconds: 0,
      active_count: 1,
      expr: "vector(1)",
      summary: "Heartbeat",
      health: "ok",
      evaluation_ms: 0.2,
      is_meta: true,
    })

    const apiFetch = createMockApiFetch({
      status: {
        prometheus: { configured: true, healthy: true },
        loki: { configured: false, healthy: false },
        tempo: { configured: false, healthy: false },
        hubble: { configured: false, healthy: false },
        alertmanager: { configured: true, healthy: true },
        links: [],
      },
      alerts: {
        configured: true,
        read_only: false,
        firing_count: 1,
        silenced_count: 1,
        inhibited_count: 1,
        meta_count: 1,
        alerts: [
          {
            fingerprint: "fp-silenced",
            alertname: "KubeJobFailed",
            severity: "warning",
            namespace: "batch",
            state: "suppressed",
            summary: "Job failed",
            starts_at: "2026-11-27T10:00:00Z",
            labels: { job_name: "nightly-sync-01" },
            is_meta: false,
            silenced_by: ["sil-1"],
            inhibited_by: [],
          },
          {
            fingerprint: "fp-inhibited",
            alertname: "KubeJobFailed",
            severity: "critical",
            namespace: "batch",
            state: "suppressed",
            summary: "Job failed inhibited",
            starts_at: "2026-11-27T10:05:00Z",
            labels: { job_name: "nightly-sync-02" },
            is_meta: false,
            silenced_by: [],
            inhibited_by: ["fp-active"],
          },
          {
            fingerprint: "fp-active",
            alertname: "KubeNodeNotReady",
            severity: "critical",
            namespace: "kube-system",
            state: "active",
            summary: "Node not ready",
            starts_at: "2026-11-27T11:00:00Z",
            labels: { instance: "node-3" },
            is_meta: false,
            silenced_by: [],
            inhibited_by: [],
          },
          {
            fingerprint: "fp-watchdog",
            alertname: "Watchdog",
            severity: "none",
            namespace: "",
            state: "active",
            summary: "Heartbeat",
            starts_at: "2026-11-27T09:00:00Z",
            labels: {},
            is_meta: true,
            silenced_by: [],
            inhibited_by: [],
          },
        ],
        silences: [],
      },
      rules: {
        configured: true,
        groups_count: 2,
        firing_count: 0,
        pending_count: 0,
        healthy_count: 65,
        recording_count: 0,
        meta_firing_count: 1,
        rules: manyRules,
      },
    })
    resetTestSdk({ apiFetch })

    const Page = plugin.routes![0].element
    render(<Page pluginId="observability" />)

    // Deep-linked straight to Alerts & Rules tab
    const alertsTab = await screen.findByRole("tab", { name: "Alerts & Rules" })
    expect(alertsTab).toHaveAttribute("aria-selected", "true")

    const alertsTable = await screen.findByTestId("alerts-table")
    expect(alertsTable).toHaveTextContent("nightly-sync-01")
    expect(alertsTable).toHaveTextContent("nightly-sync-02")
    expect(alertsTable).toHaveTextContent("Inhibited")
    expect(alertsTable).toHaveTextContent("Silenced")
    expect(alertsTable).not.toHaveTextContent("Watchdog")

    // Active alert sorted before inhibited & silenced
    const rows = within(alertsTable).getAllByRole("row")
    expect(rows[1]).toHaveTextContent("KubeNodeNotReady")
    expect(rows[2]).toHaveTextContent("Inhibited")
    expect(rows[3]).toHaveTextContent("Silenced")

    // Rules matrix hides Watchdog by default and paginates at 50/page
    const rulesPanel = await screen.findByTestId("prometheus-rules-panel")
    expect(within(rulesPanel).getByTestId("rules-filter-firing")).toHaveTextContent("0")
    expect(within(rulesPanel).getByTestId("prometheus-rules-table")).not.toHaveTextContent("Watchdog")
    expect(within(rulesPanel).getByTestId("rules-page-counter")).toHaveTextContent("Page 1 / 2")
    expect(within(rulesPanel).getByTestId("prometheus-rules-table")).toHaveTextContent("BulkRule_01")
    expect(within(rulesPanel).getByTestId("prometheus-rules-table")).not.toHaveTextContent("BulkRule_55")

    fireEvent.click(within(rulesPanel).getByRole("button", { name: "Next" }))
    expect(within(rulesPanel).getByTestId("rules-page-counter")).toHaveTextContent("Page 2 / 2")
    expect(within(rulesPanel).getByTestId("prometheus-rules-table")).toHaveTextContent("BulkRule_55")

    // Toggling Show heartbeat reveals Watchdog in rules matrix
    fireEvent.click(within(rulesPanel).getByTestId("rules-toggle-heartbeat"))
    expect(within(rulesPanel).getByTestId("rules-filter-firing")).toHaveTextContent("1")
  })

  it("excludes Watchdog / InfoInhibitor meta alerts and rules from tab red dot", async () => {
    const apiFetch = createMockApiFetch({
      status: {
        prometheus: { configured: true, healthy: true },
        loki: { configured: false, healthy: false },
        tempo: { configured: false, healthy: false },
        hubble: { configured: false, healthy: false },
        alertmanager: { configured: true, healthy: true },
        links: [],
      },
      alerts: {
        configured: true,
        read_only: false,
        firing_count: 0,
        silenced_count: 0,
        inhibited_count: 0,
        meta_count: 2,
        alerts: [
          {
            fingerprint: "fp-meta-1",
            alertname: "Watchdog",
            severity: "none",
            namespace: "",
            state: "active",
            summary: "Heartbeat",
            starts_at: "2026-11-27T11:00:00Z",
            labels: {},
            is_meta: true,
          },
          {
            fingerprint: "fp-meta-2",
            alertname: "InfoInhibitor",
            severity: "none",
            namespace: "",
            state: "active",
            summary: "Info inhibitor",
            starts_at: "2026-11-27T11:00:00Z",
            labels: {},
            is_meta: true,
          },
        ],
        silences: [],
      },
      rules: {
        configured: true,
        groups_count: 1,
        firing_count: 0,
        pending_count: 0,
        healthy_count: 1,
        recording_count: 0,
        meta_firing_count: 1,
        rules: [
          {
            group: "general.rules",
            name: "Watchdog",
            kind: "alerting",
            state: "firing",
            severity: "none",
            duration_seconds: 0,
            active_count: 1,
            expr: "vector(1)",
            summary: "Heartbeat",
            health: "ok",
            evaluation_ms: 0.4,
            is_meta: true,
          },
        ],
      },
    })
    resetTestSdk({ apiFetch })

    const Page = plugin.routes![0].element
    render(<Page pluginId="observability" />)

    const alertsTab = await screen.findByRole("tab", { name: "Alerts & Rules" })
    expect(alertsTab.querySelector(".bg-danger")).toBeNull()
  })

  it("opens Incident Triage Sheet with job_name correlation, real PluginLink deep-links, quick silence, and degraded states", async () => {
    const apiFetch = createMockApiFetch({
      status: {
        prometheus: { configured: false, healthy: false },
        loki: { configured: false, healthy: false },
        tempo: { configured: false, healthy: false },
        hubble: { configured: false, healthy: false },
        alertmanager: { configured: true, healthy: true },
        links: [],
      },
      alerts: {
        configured: true,
        read_only: false,
        firing_count: 2,
        silenced_count: 0,
        meta_count: 0,
        alerts: [
          {
            fingerprint: "fp-001",
            alertname: "KubePodCrashLooping",
            severity: "critical",
            namespace: "payments",
            state: "active",
            summary: "Checkout container crashing",
            starts_at: "2026-11-27T11:00:00Z",
            labels: {
              alertname: "KubePodCrashLooping",
              namespace: "payments",
              pod: "checkout-7f9b",
              job_name: "checkout-cron",
              node: "pve-node-1",
              vmid: "105",
              app: "checkout",
            },
            is_meta: false,
          },
          {
            fingerprint: "fp-002",
            alertname: "NodeDiskPressure",
            severity: "warning",
            namespace: "ops",
            state: "active",
            summary: "Disk pressure on node",
            starts_at: "2026-11-27T11:10:00Z",
            labels: {
              alertname: "NodeDiskPressure",
              namespace: "ops",
              node: "pve-node-2",
            },
            is_meta: false,
          },
        ],
        silences: [],
      },
      extra: (path) => {
        if (path.startsWith("/plugins/observability/alerts/correlate")) {
          if (path.includes("pod=checkout-7f9b")) {
            return {
              alertname: "KubePodCrashLooping",
              fingerprint: "fp-001",
              kubernetes: {
                namespace: "payments",
                pod: "checkout-7f9b",
                phase: "Running",
                ready: "0/1",
                restarts: 4,
                waiting_reason: "CrashLoopBackOff",
                last_terminated_at: "2026-11-27T10:59:00Z",
                node_name: "k8s-worker-1",
                warning_events: [
                  {
                    type: "Warning",
                    reason: "BackOff",
                    message: "Back-off restarting failed container",
                    involved_object: "Pod/checkout-7f9b",
                    count: 5,
                    last_seen: "2026-11-27T11:00:00Z",
                  },
                ],
                route: "/p/kubernetes",
              },
              argocd: {
                name: "checkout",
                project: "core",
                namespace: "payments",
                sync_status: "OutOfSync",
                health_status: "Degraded",
                revision: "abcdef123456",
                self_heal: true,
                out_of_sync_count: 2,
                route: "/p/gitops_argocd",
              },
              proxmox: {
                host: "pve-node-1",
                status: "online",
                cpu_ratio: 0.72,
                mem_ratio: 0.85,
                guest: {
                  vmid: 105,
                  kind: "qemu",
                  name: "checkout-vm",
                  status: "running",
                  node: "pve-node-1",
                  cpu_ratio: 0.55,
                  mem_ratio: 0.78,
                },
                route: "/p/proxmox",
              },
              provider_statuses: {
                kubernetes: "ok",
                argocd: "ok",
                proxmox: "ok",
              },
            }
          }
          return {
            alertname: "NodeDiskPressure",
            fingerprint: "fp-002",
            kubernetes: null,
            argocd: null,
            proxmox: null,
            provider_statuses: {
              kubernetes: "ok",
              argocd: "unavailable",
              proxmox: "error",
            },
          }
        }
        return undefined
      },
    })
    resetTestSdk({ apiFetch })

    const Page = plugin.routes![0].element
    render(<Page pluginId="observability" />)

    fireEvent.click(await screen.findByRole("tab", { name: "Alerts & Rules" }))
    await screen.findByTestId("alerts-table")

    const triageButtons = screen.getAllByRole("button", { name: "Triage" })
    fireEvent.click(triageButtons[0])

    const sheet = await screen.findByTestId("alert-triage-sheet")
    const kubeCard = await within(sheet).findByTestId("triage-kubernetes")
    expect(kubeCard).toHaveTextContent("payments/checkout-7f9b")
    expect(kubeCard).toHaveTextContent("CrashLoopBackOff")
    expect(
      kubeCard.querySelector('a[href="/p/kubernetes?tab=pods&ns=payments&pod=checkout-7f9b"]'),
    ).not.toBeNull()

    expect(
      apiFetch.mock.calls.some(
        ([p]) =>
          typeof p === "string"
          && p.startsWith("/plugins/observability/alerts/correlate")
          && p.includes("job_name=checkout-cron"),
      ),
    ).toBe(true)

    const argoCard = within(sheet).getByTestId("triage-argocd")
    expect(argoCard.querySelector('a[href="/p/gitops_argocd?app=checkout"]')).not.toBeNull()

    const proxmoxCard = within(sheet).getByTestId("triage-proxmox")
    expect(proxmoxCard.querySelector('a[href="/p/proxmox?vmid=105"]')).not.toBeNull()

    fireEvent.click(within(sheet).getByRole("button", { name: "Silence Alert" }))
    expect(await screen.findByTestId("create-silence-sheet")).toBeInTheDocument()
    fireEvent.click(
      within(screen.getByTestId("create-silence-sheet")).getByRole("button", { name: "Close" }),
    )

    fireEvent.click(screen.getByText("NodeDiskPressure"))
    const secondSheet = await screen.findByTestId("alert-triage-sheet")
    expect(await within(secondSheet).findByTestId("triage-kubernetes")).toHaveTextContent(
      "No matching Kubernetes Pod",
    )
    expect(within(secondSheet).getByTestId("triage-argocd")).toHaveTextContent(
      "not configured or unavailable",
    )
    expect(within(secondSheet).getByTestId("triage-proxmox")).toHaveTextContent(
      "Failed to query correlation provider",
    )
  })

  it("renders all 4 pillars, Service Flow Map, and TraceWaterfallSheet unset localization cleanly in Chinese locale", async () => {
    const apiFetch = createMockApiFetch({
      status: {
        prometheus: { configured: true, healthy: true },
        loki: { configured: true, healthy: true },
        tempo: { configured: true, healthy: true },
        hubble: { configured: true, healthy: true },
        alertmanager: { configured: true, healthy: true },
        links: [],
      },
      metrics: { configured: true, cards: [] },
      alerts: {
        configured: true,
        read_only: true,
        firing_count: 1,
        silenced_count: 0,
        inhibited_count: 0,
        meta_count: 0,
        alerts: [
          {
            fingerprint: "fp-zh",
            alertname: "PodOOM",
            severity: "critical",
            namespace: "default",
            state: "active",
            summary: "内存溢出",
            starts_at: "2026-11-27T11:00:00Z",
            labels: { namespace: "default" },
            is_meta: false,
            silenced_by: [],
            inhibited_by: [],
          },
        ],
        silences: [],
      },
      extra: (path) => {
        if (path.startsWith("/plugins/observability/alerts/correlate")) {
          return {
            alertname: "PodOOM",
            fingerprint: "fp-zh",
            kubernetes: null,
            argocd: null,
            proxmox: null,
            provider_statuses: {
              kubernetes: "unavailable",
              argocd: "unavailable",
              proxmox: "unavailable",
            },
          }
        }
        return undefined
      },
    })
    resetTestSdk({ locale: "zh", apiFetch })

    const Page = plugin.routes![0].element
    render(<Page pluginId="observability" />)

    // Verify all 4 Chinese tabs
    const tabs = await screen.findAllByRole("tab")
    expect(tabs.map((el) => el.textContent)).toEqual(["指标", "日志", "服务链路", "告警与规则"])

    // Pillar 1: 指标
    expect(await screen.findByTestId("top-consumers-grid")).toHaveTextContent("资源消耗排行")
    expect(screen.queryByTestId("metrics-diagnostics-panel")).toBeNull()
    expect(await screen.findByTestId("promql-explorer-panel")).toHaveTextContent("PromQL 查询器")
    expect(await screen.findByTestId("scrape-targets-panel")).toHaveTextContent("采集目标健康")

    // Pillar 2: 日志
    fireEvent.click(screen.getByRole("tab", { name: "日志" }))
    expect(await screen.findByTestId("logs-pill-errors-warnings")).toHaveTextContent("仅看错误与警告")
    expect(screen.getByTestId("logs-pill-exclude-noise")).toHaveTextContent("排除健康检查与 200")
    expect(await screen.findByTestId("log-volume-histogram")).toHaveTextContent("日志量分布")
    expect(screen.getByTestId("log-trace-pill")).toHaveAttribute("title", "查看链路")

    // Pillar 3: 服务链路 + 实时流 + Tempo 瀑布图 (含“未设置”状态)
    fireEvent.click(screen.getByRole("tab", { name: "服务链路" }))
    const flowPanel = await screen.findByTestId("service-flow-map-panel")
    const flowSearch = within(flowPanel).getByTestId("flow-search-input")
    expect(flowSearch).toHaveAttribute("placeholder", "筛选服务、Pod、端口…")
    expect(flowSearch.parentElement).toHaveClass("w-full", "min-w-0", "sm:w-56")
    expect(within(flowPanel).getByTestId("flow-inspector-tab-flows")).toHaveTextContent("实时网络流")
    fireEvent.click(within(flowPanel).getByTestId("flow-inspector-tab-traces"))
    expect(await within(flowPanel).findByTestId("traces-panel")).toHaveTextContent("检索")
    fireEvent.click(screen.getByText("POST /checkout"))
    const waterfallSheet = await screen.findByTestId("trace-waterfall-sheet")
    expect(waterfallSheet).toHaveTextContent("链路瀑布图")
    const grid = await within(waterfallSheet).findByTestId("trace-waterfall-grid")
    fireEvent.click(within(grid).getByRole("button", { name: /payments · AuditEmit/i }))
    expect(within(waterfallSheet).getByTestId("trace-span-inspector")).toHaveTextContent("未设置")
    fireEvent.click(within(waterfallSheet).getByRole("button", { name: "关闭" }))

    // Pillar 4: 告警与规则 + 排查抽屉
    fireEvent.click(screen.getByRole("tab", { name: "告警与规则" }))
    await screen.findByTestId("alerts-table")
    expect(await screen.findByTestId("prometheus-rules-panel")).toHaveTextContent(
      "Prometheus 规则矩阵",
    )
    fireEvent.click(screen.getByRole("button", { name: "排查" }))
    const sheet = await screen.findByTestId("alert-triage-sheet")
    expect(sheet).toHaveTextContent("告警联动排查")
    expect(await within(sheet).findByTestId("triage-kubernetes")).toHaveTextContent("未启用")
  })

  it("honors ?tab=logs&ns=payments&pod=checkout-api-1 mount deep-link and executes Chinese silence lifecycle", async () => {
    window.history.replaceState(null, "", "/?tab=logs&ns=payments&pod=checkout-api-1")

    const apiFetch = createMockApiFetch({
      status: {
        prometheus: { configured: false, healthy: false },
        loki: { configured: true, healthy: true },
        tempo: { configured: false, healthy: false },
        hubble: { configured: false, healthy: false },
        alertmanager: { configured: true, healthy: true },
        links: [],
      },
      alerts: {
        configured: true,
        read_only: false,
        firing_count: 0,
        silenced_count: 1,
        inhibited_count: 0,
        meta_count: 0,
        alerts: [],
        silences: [
          {
            id: "sil-1",
            created_by: "sajo",
            comment: "维护",
            starts_at: "2026-11-27T10:00:00Z",
            ends_at: "2026-11-27T12:00:00Z",
            state: "active",
            matchers: [{ name: "alertname", value: "HighMem", is_regex: false }],
          },
        ],
      },
      extra: (path, options) => {
        if (path === "/plugins/observability/silences/preview" && options?.method === "POST") {
          return {
            token: "example-token-placeholder",
            action_id: "create_silence",
            target: "alertname=HighMem",
            risk: "reversible",
            summary: "创建静默规则",
            warnings: [],
            expires_at: "2026-11-27T12:10:00Z",
          }
        }
        if (path === "/plugins/observability/silences/execute" && options?.method === "POST") {
          return {
            audit_id: "aud-0100",
            action_id: "create_silence",
            target: "alertname=HighMem",
            status: "succeeded",
            message: "静默已创建",
            details: {},
          }
        }
        if (path === "/plugins/observability/silences/sil-1/expire/preview" && options?.method === "POST") {
          return {
            token: "example-token-placeholder",
            action_id: "expire_silence",
            target: "sil-1",
            risk: "reversible",
            summary: "结束静默 sil-1",
            warnings: [],
            expires_at: "2026-11-27T12:10:00Z",
          }
        }
        if (path === "/plugins/observability/silences/sil-1/expire/execute" && options?.method === "POST") {
          return {
            audit_id: "aud-0101",
            action_id: "expire_silence",
            target: "sil-1",
            status: "succeeded",
            message: "静默已结束",
            details: {},
          }
        }
        return undefined
      },
    })
    resetTestSdk({ locale: "zh", apiFetch })

    const Page = plugin.routes![0].element
    render(<Page pluginId="observability" />)

    expect(await screen.findByRole("tab", { name: "日志" })).toHaveAttribute("aria-selected", "true")
    expect(screen.getByLabelText("命名空间")).toHaveValue("payments")
    expect(screen.getByLabelText("Pod")).toHaveValue("checkout-api-1")
    expect(
      apiFetch.mock.calls.some(
        ([p]) =>
          typeof p === "string"
          && p.startsWith("/plugins/observability/logs/query")
          && p.includes("namespace=payments")
          && p.includes("pod=checkout-api-1"),
      ),
    ).toBe(true)

    fireEvent.click(screen.getByRole("tab", { name: "告警与规则" }))
    expect(await screen.findByTestId("silences-table")).toHaveTextContent("alertname=HighMem")

    fireEvent.click(screen.getByRole("button", { name: "新建静默" }))
    const sheet = await screen.findByTestId("create-silence-sheet")
    fireEvent.change(within(sheet).getByLabelText("匹配值 1"), { target: { value: "HighMem" } })
    fireEvent.click(within(sheet).getByText("预览并创建静默"))
    const dialog = await screen.findByTestId("confirm-action-dialog")
    fireEvent.click(within(dialog).getByRole("button", { name: "确认执行" }))
    expect(await screen.findByText(/aud-0100/)).toBeInTheDocument()

    fireEvent.click(screen.getByRole("button", { name: "结束" }))
    const expireDialog = await screen.findByTestId("confirm-action-dialog")
    fireEvent.click(within(expireDialog).getByRole("button", { name: "确认执行" }))
    expect(await screen.findByText(/aud-0101/)).toBeInTheDocument()
  })
})
