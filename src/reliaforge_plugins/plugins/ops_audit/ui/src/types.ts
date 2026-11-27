import type { ActionRiskLevel } from "@reliaforge/plugin-sdk"

export type AuditStatus = "succeeded" | "failed" | "blocked"

export interface AuditEntry {
  id: string
  occurred_at: string
  actor: string
  plugin_id: string
  action_id: string
  target: string
  risk: ActionRiskLevel
  status: AuditStatus
  summary: string
  metadata: Record<string, unknown>
}

export interface AuditEntriesResponse {
  total: number
  entries: AuditEntry[]
}

export interface AuditSummaryResponse {
  persistent: boolean
  total_entries: number
  last_24h: {
    total: number
    succeeded: number
    failed: number
    blocked: number
  }
}

export interface AuditFilters {
  plugin: string
  actor: string
  risk: string
  status: string
}
