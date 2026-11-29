import type { ActionRiskLevel } from "@reliaforge/plugin-sdk"

export type ArgoAction = "refresh" | "hard_refresh" | "sync" | "rollback"

export interface ArgoApplication {
  name: string
  project: string
  namespace: string
  sync_status: "Synced" | "OutOfSync" | "Unknown" | string
  health_status: "Healthy" | "Progressing" | "Degraded" | "Missing" | "Unknown" | string
  revision: string
  repo_url?: string
  self_heal: boolean
  prune: boolean
  out_of_sync_count: number
  web_url: string
  allowed_actions: string[]
}

export interface ArgoResource {
  kind: string
  namespace: string
  name: string
  status: string
  health: string
  health_message?: string
  uid?: string
  parent_refs?: string[]
  depth?: number
}

export interface ArgoApplicationsResponse {
  configured: boolean
  read_only: boolean
  argocd_web_url: string
  applications: ArgoApplication[]
}

export interface ArgoRevisionHistoryItem {
  id: number
  revision: string
  deployed_at: string
  deploy_started_at: string | null
  source_repo: string
  initiated_by: string
}

export interface ArgoApplicationDetailResponse extends ArgoApplication {
  resources: ArgoResource[]
  auto_sync?: boolean
  rollback_blocked_reason?: string | null
  history?: ArgoRevisionHistoryItem[]
}

export interface ArgoResourceDiff {
  kind: string
  group: string
  namespace: string
  name: string
  status: string
  unified_diff: string
  redacted: boolean
}

export interface ArgoApplicationDiffResponse {
  name: string
  has_diff: boolean
  total_resources: number
  changed_resources: number
  diffs: ArgoResourceDiff[]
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
