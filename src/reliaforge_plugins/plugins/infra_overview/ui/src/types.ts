export interface DeepLink {
  label: string
  href: string
}

export interface ProviderSummary {
  id: string
  status: "healthy" | "degraded" | "unavailable" | string
  summary: string
}

export interface TopologyGuest {
  vmid: number
  kind: string
  name: string
  status: string
  k8s_node?: string | null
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
  warning_events: number
}

export interface AlertsSnapshot {
  firing: number
  silenced: number
}

export interface ArgocdSnapshot {
  total: number
  synced: number
  healthy: number
}

export interface RecentAuditItem {
  id: string
  occurred_at: string
  actor: string
  plugin_id: string
  action_id: string
  target: string
  status: string
}

export interface CatalogItem {
  id: string
  name: string
  category: string
  status: "healthy" | "degraded" | "unknown" | string
  summary: string
  workload_ref?: string | null
  links: DeepLink[]
}

export interface InfraSnapshotResponse {
  generated_at: string
  providers: ProviderSummary[]
  topology: TopologyHost[]
  kubernetes: KubernetesSnapshot | null
  alerts: AlertsSnapshot | null
  argocd: ArgocdSnapshot | null
  recent_audit: RecentAuditItem[]
  catalog: CatalogItem[]
  platform_links: DeepLink[]
}
