import type { ActionRiskLevel } from "@reliaforge/plugin-sdk"

export interface DeepLink {
  label: string
  href: string
}

export interface K8sNode {
  name: string
  ready: boolean
  version: string
  roles: string[]
  internal_ip: string
  cpu_usage_cores: number | null
  cpu_capacity_cores: number
  mem_usage_bytes: number | null
  mem_capacity_bytes: number
}

export interface K8sSummaryResponse {
  cluster_name: string
  configured: boolean
  read_only: boolean
  links: DeepLink[]
  nodes: K8sNode[]
  counts: {
    namespaces: number
    pods_running: number
    pods_total: number
    pods_succeeded?: number
    pods_failed?: number
    pods_pending?: number
    pods_unhealthy?: number
    deployments: number
    warning_events: number
  }
}

export interface K8sNamespace {
  name: string
  phase: string
  pod_count: number
  actions_allowed: boolean
}

export interface K8sNamespacesResponse {
  namespaces: K8sNamespace[]
}

export interface K8sWorkload {
  kind: string
  namespace: string
  name: string
  ready: number
  desired: number
  status: "healthy" | "progressing" | "degraded" | string
  images: string[]
  gitops_managed: boolean
  gitops_app: string | null
  allowed_actions: string[]
  created_at: string
}

export interface K8sWorkloadsResponse {
  workloads: K8sWorkload[]
}

export interface K8sPod {
  namespace: string
  name: string
  phase: string
  ready: string
  restarts: number
  node_name: string
  pod_ip: string
  containers: string[]
  exec_allowed: boolean
  delete_allowed: boolean
  created_at: string
  last_terminated_at?: string | null
  waiting_reason?: string | null
}

export interface K8sPodsResponse {
  pods: K8sPod[]
}

export interface K8sService {
  namespace: string
  name: string
  type: string
  cluster_ip: string
  ports: string[]
}

export interface K8sHttpRoute {
  namespace: string
  name: string
  hostnames: string[]
  gateways: string[]
  accepted: boolean
}

export interface K8sCertificate {
  namespace: string
  name: string
  ready: boolean
  not_after: string
}

export interface K8sNetworkResponse {
  gateway_api_available: boolean
  cert_manager_available: boolean
  services: K8sService[]
  http_routes: K8sHttpRoute[]
  certificates: K8sCertificate[]
}

export interface K8sPvc {
  namespace: string
  name: string
  phase: string
  capacity: string
  storage_class: string
}

export interface K8sStorageResponse {
  pvcs: K8sPvc[]
}

export interface K8sEvent {
  namespace: string
  type: "Normal" | "Warning" | string
  reason: string
  involved_object: string
  message: string
  count: number
  last_seen: string
}

export interface K8sEventsResponse {
  events: K8sEvent[]
}

export interface K8sManifestResponse {
  kind: string
  namespace: string
  name: string
  redacted_fields: string[]
  manifest: Record<string, unknown>
}

export interface K8sPodLogsResponse {
  namespace: string
  pod: string
  container: string
  lines: string[]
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
