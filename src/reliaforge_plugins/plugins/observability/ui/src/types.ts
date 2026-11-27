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
  links: DeepLink[]
}

export interface LogLabelsResponse {
  labels: string[]
}

export interface LogLabelValuesResponse {
  label: string
  values: string[]
}

export interface LokiLogEntry {
  timestamp: string
  line: string
  labels: Record<string, string>
}

export interface LogQueryResponse {
  query: string
  entries: LokiLogEntry[]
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
