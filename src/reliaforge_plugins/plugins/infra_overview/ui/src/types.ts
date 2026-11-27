export interface DeepLink {
  label: string
  href: string
}

export interface ProviderSummary {
  id: string
  status: "healthy" | "degraded" | "unavailable" | string
  summary: string
  metrics?: Record<string, number>
}

export interface AttentionItem {
  id: string
  source: "observability" | "kubernetes" | "gitops_argocd" | "proxmox" | string
  severity: "warning" | "danger"
  kind: string
  target: string
  count?: number | null
  detail: string
  route: string
}

export interface TopologyK8sNodeDetail {
  name: string
  ready: boolean
  pods_running: number
  pods_total: number
  cpu_ratio?: number | null
  mem_ratio?: number | null
}

export interface TopologyGuest {
  vmid: number
  kind: string
  name: string
  status: string
  cpu_ratio?: number | null
  mem_ratio?: number | null
  k8s_node?: string | null
  k8s_node_detail?: TopologyK8sNodeDetail | null
}

export interface TopologyHost {
  host: string
  status: string
  cpu_ratio: number
  mem_ratio: number
  guests: TopologyGuest[]
}

export interface KubernetesSnapshot {
  nodes_ready: number
  nodes_total: number
  pods_running: number
  pods_total: number
  pods_succeeded?: number
  pods_failed?: number
  pods_pending?: number
  pods_unhealthy?: number
  warning_events: number
  restarting_pods?: number
}

export interface AlertsSnapshot {
  firing: number
  silenced: number
  meta?: number
}

export interface ArgocdSnapshot {
  total: number
  synced: number
  healthy: number
  out_of_sync?: number
  degraded?: number
}

export interface RecentAuditItem {
  id: string
  occurred_at: string
  actor: string
  plugin_id: string
  action_id: string
  target: string
  risk?: string
  status: string
  summary?: string
}

export interface CatalogItem {
  id: string
  name: string
  category: string
  status: "healthy" | "degraded" | "stopped" | "unknown" | string
  summary: string
  workload_ref?: string | null
  proxmox_vmid?: number | null
  links: DeepLink[]
}

export interface InfraSnapshotResponse {
  generated_at: string
  providers: ProviderSummary[]
  attention_items?: AttentionItem[]
  topology: TopologyHost[]
  kubernetes: KubernetesSnapshot | null
  alerts: AlertsSnapshot | null
  argocd: ArgocdSnapshot | null
  recent_audit: RecentAuditItem[]
  catalog: CatalogItem[]
  platform_links: DeepLink[]
}
