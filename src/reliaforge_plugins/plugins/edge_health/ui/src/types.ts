import type { ActionRiskLevel } from "@reliaforge/plugin-sdk"

export type EdgeKind = "http" | "tcp" | "tls" | "dns"
export type IssueSeverity = "warning" | "danger"

export interface EdgeAttentionItem {
  id: string
  kind: EdgeKind
  target: string
  severity: IssueSeverity
  detail: string
}

export interface EdgeHealthSummaryResponse {
  configured: boolean
  targets_total: number
  targets_healthy: number
  targets_degraded: number
  targets_down: number
  certs_total: number
  certs_expiring_soon: number
  certs_expired: number
  dns_total: number
  dns_failing: number
  min_cert_days_remaining: number | null
  issues: EdgeAttentionItem[]
}

export interface EndpointProbeResult {
  id: string
  name: string
  kind: "http" | "tcp"
  target: string
  status: "healthy" | "degraded" | "down" | "unknown"
  status_code: number | null
  latency_ms: number | null
  latency_history_ms: number[]
  detail: string
  checked_at: string | null
}

export interface TlsCertResult {
  id: string
  host: string
  port: number
  status: "healthy" | "expiring_soon" | "expired" | "error"
  days_remaining: number | null
  not_after: string | null
  issuer: string
  subject: string
  sans: string[]
  detail: string
  checked_at: string | null
}

export interface DnsCheckResult {
  id: string
  hostname: string
  record_type: "A" | "AAAA" | "CNAME"
  resolver: string
  status: "healthy" | "mismatch" | "error"
  expected_values: string[]
  resolved_values: string[]
  latency_ms: number | null
  detail: string
  checked_at: string | null
}

export interface EdgeHealthSnapshotResponse {
  configured: boolean
  last_probed_at: string | null
  summary: EdgeHealthSummaryResponse
  targets: EndpointProbeResult[]
  tls_certs: TlsCertResult[]
  dns_checks: DnsCheckResult[]
}

export interface EdgeActionPreviewResponse {
  token: string
  action_id: "probe_now"
  target: string
  risk: ActionRiskLevel
  summary: string
  warnings: string[]
  expires_at: string
}

export interface EdgeActionExecuteResponse {
  audit_id: string
  action_id: string
  target: string
  status: "succeeded" | "failed" | "blocked"
  message: string
  details: Record<string, unknown>
}
