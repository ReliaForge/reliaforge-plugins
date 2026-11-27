import type { ActionRiskLevel } from "@reliaforge/plugin-sdk"

export type ArgoAction = "refresh" | "hard_refresh" | "sync"

export interface ArgoApplication {
  name: string
  project: string
  namespace: string
  sync_status: "Synced" | "OutOfSync" | "Unknown" | string
  health_status: "Healthy" | "Progressing" | "Degraded" | "Missing" | "Unknown" | string
  revision: string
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
}

export interface ArgoApplicationsResponse {
  configured: boolean
  read_only: boolean
  argocd_web_url: string
  applications: ArgoApplication[]
}

export interface ArgoApplicationDetailResponse extends ArgoApplication {
  resources: ArgoResource[]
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
