import type { ActionRiskLevel } from "@reliaforge/plugin-sdk"

export type DockerActionType =
  | "start"
  | "stop"
  | "restart"
  | "restart_stack"
  | "pull_stack"
  | "recreate_stack"
export type DockerTargetType = "container" | "stack"

export interface DockerAttentionItem {
  id: string
  kind: "container_unhealthy" | "container_exited" | "stack_degraded"
  target: string
  severity: "warning" | "danger"
  detail: string
}

export interface DockerSummaryResponse {
  configured: boolean
  read_only: boolean
  stacks_total: number
  stacks_healthy: number
  containers_total: number
  containers_running: number
  containers_unhealthy: number
  containers_exited: number
  issues: DockerAttentionItem[]
}

export interface DockerStack {
  name: string
  status: "healthy" | "degraded" | "stopped" | string
  containers_total: number
  containers_running: number
  containers_unhealthy: number
  containers_exited: number
  services: string[]
  config_files: string[]
  working_dir: string
  has_compose_file: boolean
  drift_detected?: boolean
  allowed_actions: string[]
}

export interface DockerStacksResponse {
  configured: boolean
  read_only: boolean
  stacks: DockerStack[]
}

export interface DockerContainer {
  id: string
  short_id: string
  name: string
  image: string
  state: string
  health_status: string
  status_text: string
  project: string
  service: string
  created_at: string
  ports: string[]
  cpu_percent?: number | null
  mem_usage_bytes?: number | null
  mem_limit_bytes?: number | null
  mem_percent?: number | null
  allowed_actions: string[]
  exec_allowed: boolean
}

export interface DockerContainersResponse {
  configured: boolean
  read_only: boolean
  containers: DockerContainer[]
}

export interface DockerMount {
  type: string
  source: string
  destination: string
  mode: string
  rw: boolean
}

export interface DockerNetworkAttachment {
  name: string
  ip_address: string
  mac_address: string
  aliases: string[]
}

export interface DockerContainerDetailResponse {
  id: string
  short_id: string
  name: string
  image: string
  state: string
  health_status: string
  status_text: string
  project: string
  service: string
  created_at: string
  started_at: string
  restart_count: number
  exit_code: number | null
  command: string[]
  ports: string[]
  cpu_percent: number | null
  mem_usage_bytes: number | null
  mem_limit_bytes: number | null
  mem_percent: number | null
  net_rx_bytes: number | null
  net_tx_bytes: number | null
  pids: number | null
  mounts: DockerMount[]
  networks: DockerNetworkAttachment[]
  env_keys: string[]
  labels: Record<string, string>
  allowed_actions: string[]
  exec_allowed: boolean
}

export interface DockerStackDiffResponse {
  project: string
  compose_file: string
  has_changes: boolean
  unified_diff: string
  summary: string
  services_changed: string[]
  redacted_envs?: string[]
}

export interface DockerLogLine {
  timestamp: string | null
  stream: "stdout" | "stderr" | "tty"
  message: string
}

export interface DockerLogsResponse {
  container_id: string
  container_name: string
  lines: DockerLogLine[]
}

export interface DockerActionPreviewResponse {
  token: string
  action_id: DockerActionType
  target_type: DockerTargetType
  target: string
  risk: ActionRiskLevel
  summary: string
  warnings: string[]
  expires_at: string
}

export interface DockerActionExecuteResponse {
  audit_id: string
  action_id: string
  target: string
  status: "succeeded" | "failed" | "blocked"
  message: string
  details: Record<string, unknown>
}
