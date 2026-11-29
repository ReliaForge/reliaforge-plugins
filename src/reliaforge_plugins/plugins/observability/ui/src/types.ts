import type { ActionRiskLevel } from "@reliaforge/plugin-sdk"

export interface DeepLink {
  label: string
  href: string
}

export interface BackendHealth {
  configured: boolean
  healthy: boolean
}

export interface ObservabilityStatusResponse {
  prometheus: BackendHealth
  loki: BackendHealth
  alertmanager: BackendHealth
  tempo?: BackendHealth
  hubble?: BackendHealth
  links: DeepLink[]
}

export interface LogLabelsResponse {
  labels: string[]
}

export interface LogLabelValuesResponse {
  label: string
  values: string[]
}

export interface LogVolumeBucket {
  timestamp: number
  end_timestamp?: number | null
  total: number
  error: number
  warn: number
  info: number
}

export interface LokiLogEntry {
  timestamp: string
  line: string
  labels: Record<string, string>
  level?: string | null
  trace_id?: string | null
}

export interface LogQueryResponse {
  query: string
  entries: LokiLogEntry[]
  volume_buckets?: LogVolumeBucket[]
}

export interface MetricSeriesPoint {
  time: number
  value: number
}

export interface MetricCard {
  id: string
  label: string
  value: string
  tone: "healthy" | "warning" | "danger" | "neutral" | string
  series: MetricSeriesPoint[]
}

export interface MetricsSummaryResponse {
  configured: boolean
  cards: MetricCard[]
}

export interface AlertItem {
  fingerprint: string
  alertname: string
  severity: string
  namespace: string
  state: string
  summary: string
  starts_at: string
  labels: Record<string, string>
  is_meta?: boolean
  silenced_by?: string[]
  inhibited_by?: string[]
}

export interface SilenceMatcher {
  name: string
  value: string
  is_regex: boolean
}

export interface SilenceItem {
  id: string
  created_by: string
  comment: string
  starts_at: string
  ends_at: string
  state: string
  matchers: SilenceMatcher[]
}

export interface AlertsResponse {
  configured: boolean
  read_only: boolean
  firing_count?: number
  silenced_count?: number
  inhibited_count?: number
  meta_count?: number
  alerts: AlertItem[]
  silences: SilenceItem[]
}

export interface ActionPreviewResponse {
  token: string
  action_id: string
  target: string
  risk: ActionRiskLevel
  summary: string
  warnings: string[]
  expires_at: string
}

export interface ActionExecuteResponse {
  audit_id: string
  action_id: string
  target: string
  status: "succeeded" | "failed" | "blocked"
  message: string
  details: Record<string, unknown>
}

export type DiagnosticQueryId =
  | "cpu_throttling"
  | "mem_working_set"
  | "disk_io_latency"
  | "network_errors"

export type DiagnosticTimeRange = "15m" | "1h" | "6h" | "24h"
export type ProviderCorrelationStatus = "ok" | "unavailable" | "error"

export interface DiagnosticQueryOption {
  id: DiagnosticQueryId
  label: string
  label_zh: string
  description: string
  description_zh: string
  unit: string
}

export interface DiagnosticMetricResult {
  id: DiagnosticQueryId
  label: string
  label_zh: string
  unit: string
  current_value: string
  tone: "healthy" | "warning" | "danger" | "neutral"
  series: MetricSeriesPoint[]
  promql_preview: string
}

export interface DiagnosticMetricsResponse {
  configured: boolean
  range: string
  available_queries: DiagnosticQueryOption[]
  selected: DiagnosticMetricResult | null
}

export interface CorrelatedKubeEvent {
  type: string
  reason: string
  message: string
  involved_object: string
  count: number
  last_seen: string
}

export interface CorrelatedKubeContext {
  namespace: string
  pod: string
  phase: string
  ready: string
  restarts: number
  waiting_reason: string | null
  last_terminated_at: string | null
  node_name: string | null
  warning_events: CorrelatedKubeEvent[]
  route: string
}

export interface CorrelatedArgoContext {
  name: string
  project: string
  namespace: string
  sync_status: string
  health_status: string
  revision: string
  self_heal: boolean
  out_of_sync_count: number
  route: string
}

export interface CorrelatedProxmoxGuest {
  vmid: number
  kind: string
  name: string
  status: string
  node: string
  cpu_ratio: number | null
  mem_ratio: number | null
}

export interface CorrelatedProxmoxContext {
  host: string
  status: string
  cpu_ratio: number
  mem_ratio: number
  guest: CorrelatedProxmoxGuest | null
  route: string
}

export interface AlertCorrelationResponse {
  alertname: string | null
  fingerprint: string | null
  kubernetes: CorrelatedKubeContext | null
  argocd: CorrelatedArgoContext | null
  proxmox: CorrelatedProxmoxContext | null
  provider_statuses: Record<string, ProviderCorrelationStatus>
}

export interface TopConsumerItem {
  rank: number
  namespace: string
  target: string
  value: number
  display_value: string
  bar_ratio: number
}

export interface TopConsumersResponse {
  configured: boolean
  limit: number
  memory_pods: TopConsumerItem[]
  cpu_pods: TopConsumerItem[]
  pod_restarts_24h: TopConsumerItem[]
  filesystem_usage: TopConsumerItem[]
}

export type PromqlExploreMode = "range" | "instant"
export type PromqlExploreRange = DiagnosticTimeRange

export interface PromqlExploreSeries {
  name: string
  labels: Record<string, string>
  points: MetricSeriesPoint[]
  instant_value: number | null
  min_value: number | null
  max_value: number | null
  last_value: number | null
}

export interface PromqlExploreResponse {
  configured: boolean
  query: string
  mode: PromqlExploreMode
  range: string
  result_type: string
  duration_ms: number
  truncated: boolean
  series: PromqlExploreSeries[]
}

export interface ScrapeTargetItem {
  job: string
  instance: string
  endpoint: string
  state: "up" | "down" | "unknown"
  last_scrape_duration_ms: number
  last_error: string
}

export interface ScrapeTargetsResponse {
  configured: boolean
  total: number
  up: number
  down: number
  targets: ScrapeTargetItem[]
}

export type TraceStatusFilter = "all" | "error" | "ok"
export type TraceTimeRange = DiagnosticTimeRange

export interface TraceServicesResponse {
  configured: boolean
  services: string[]
}

export interface TraceSummaryItem {
  trace_id: string
  root_service: string
  root_operation: string
  start_time: string
  duration_ms: number
  span_count: number
  error_count: number
}

export interface TraceSearchResponse {
  configured: boolean
  traces: TraceSummaryItem[]
}

export interface TraceSpanItem {
  span_id: string
  parent_span_id: string | null
  depth: number
  service_name: string
  operation_name: string
  start_offset_ms: number
  duration_ms: number
  status: "ok" | "error" | "unset"
  status_message: string
  attributes: Record<string, string>
  k8s_namespace: string | null
  k8s_pod: string | null
}

export interface TraceDetailResponse {
  trace_id: string
  start_time: string
  duration_ms: number
  span_count: number
  error_count: number
  services: string[]
  spans: TraceSpanItem[]
}

export interface PrometheusRuleItem {
  group: string
  name: string
  kind: "alerting" | "recording"
  state: "firing" | "pending" | "inactive" | "recording"
  severity: string
  duration_seconds: number
  active_count: number
  expr: string
  summary: string
  health: string
  evaluation_ms: number
  is_meta?: boolean
}

export interface PrometheusRulesResponse {
  configured: boolean
  groups_count: number
  firing_count: number
  pending_count: number
  healthy_count: number
  recording_count: number
  meta_firing_count?: number
  rules: PrometheusRuleItem[]
}

export type FlowMapSource = "hubble" | "k8s_tempo" | "none"
export type FlowNodeRole = "ingress" | "service" | "external"
export type FlowEdgeHealth = "healthy" | "warning" | "dropped"
export type FlowVerdictFilter = "all" | "dropped" | "anomaly"

export interface FlowMapSummary {
  total_flows: number
  forwarded: number
  dropped: number
  error: number
  anomalies: number
  services_count: number
  edges_count: number
  hidden_noise_flows: number
}

export interface FlowMapNode {
  id: string
  label: string
  namespace: string
  workload: string | null
  role: FlowNodeRole
  ports: number[]
  total_flows: number
  forwarded: number
  dropped: number
  error: number
  anomalies: number
  pod_names: string[]
  is_system: boolean
}

export interface FlowMapEdge {
  id: string
  source: string
  target: string
  protocol: string
  ports: number[]
  total_flows: number
  forwarded: number
  dropped: number
  error: number
  anomalies: number
  health: FlowEdgeHealth
  top_drop_reason: string | null
  l7_protocols: string[]
}

export interface FlowRecord {
  id: string
  timestamp: string
  source_id: string
  source_label: string
  source_namespace: string
  source_pod: string | null
  dest_id: string
  dest_label: string
  dest_namespace: string
  dest_pod: string | null
  dest_port: number | null
  protocol: string
  tcp_flags: string[]
  verdict: string
  drop_reason: string | null
  l7_summary: string | null
  is_anomaly: boolean
  is_system_noise: boolean
}

export interface ServiceFlowMapResponse {
  configured: boolean
  source: FlowMapSource
  namespaces: string[]
  summary: FlowMapSummary
  nodes: FlowMapNode[]
  edges: FlowMapEdge[]
  recent_flows: FlowRecord[]
  error: string | null
}
