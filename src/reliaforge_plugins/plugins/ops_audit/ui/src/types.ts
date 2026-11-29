import type { ActionRiskLevel } from "@reliaforge/plugin-sdk"

export type AuditStatus = "succeeded" | "failed" | "blocked"
export type AuditTimeRange = "all" | "1h" | "24h" | "7d"
export type AuditExportFormat = "jsonl" | "csv"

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
  webhook_enabled?: boolean
}

export interface AuditFilters {
  plugin: string
  actor: string
  risk: string
  status: string
  q: string
  timeRange: AuditTimeRange
}

export interface PluginCatalogNavItem {
  label?: string
  label_zh?: string | null
}

export interface PluginCatalogItem {
  id: string
  name?: string
  frontend?: {
    ui_mode?: "none" | "esm" | "schema"
    nav?: PluginCatalogNavItem[]
  }
}

export interface PluginCatalogResponse {
  plugins?: PluginCatalogItem[]
}

export interface PluginDisplayNames {
  en?: string
  zh?: string
  uiMode?: "none" | "esm" | "schema"
}

export interface ExportFeedback {
  format: AuditExportFormat
  count: number
  filtered: boolean
}
