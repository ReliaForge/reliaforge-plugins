import type { ActionRiskLevel } from "@reliaforge/plugin-sdk"

export type GuestKind = "qemu" | "lxc"
export type RrdTimeframe = "hour" | "day" | "week"
export type GuestAction =
  | "start"
  | "shutdown"
  | "reboot"
  | "stop"
  | "create_snapshot"
  | "rollback_snapshot"
  | "delete_snapshot"

export interface ProxmoxNode {
  node: string
  status: string
  cpu_ratio: number
  max_cpu: number
  mem_used_bytes: number
  mem_total_bytes: number
  uptime_seconds: number
  pve_version: string
}

export interface ProxmoxOverviewResponse {
  configured: boolean
  read_only: boolean
  console_web_url: string
  nodes: ProxmoxNode[]
  counts: {
    vms_running: number
    vms_total: number
    lxcs_running: number
    lxcs_total: number
  }
}

export interface ProxmoxGuest {
  vmid: number
  kind: GuestKind
  name: string
  status: string
  cpu_ratio: number
  cpus: number
  mem_used_bytes: number
  mem_total_bytes: number
  disk_used_bytes: number
  disk_total_bytes: number
  uptime_seconds: number
  tags: string[]
  allowed_actions: string[]
  terminal_available: boolean
  console_url: string
  ip_addresses?: string[]
  primary_ip?: string | null
}

export interface ProxmoxGuestsResponse {
  node: string
  guests: ProxmoxGuest[]
}

export interface ProxmoxStorage {
  storage: string
  type: string
  active: boolean
  used_bytes: number
  total_bytes: number
  avail_bytes: number
  used_fraction: number
  content?: string[]
}

export interface ProxmoxStorageResponse {
  node: string
  storages: ProxmoxStorage[]
}

export interface ProxmoxRrdPoint {
  time: number
  cpu_ratio: number
  mem_used_bytes: number
  mem_total_bytes: number
  netin_bps: number
  netout_bps: number
}

export interface ProxmoxRrdResponse {
  timeframe: RrdTimeframe
  points: ProxmoxRrdPoint[]
}

export interface ProxmoxTask {
  upid: string
  type: string
  status: string
  state: string
  user: string
  starttime: number
  endtime: number | null
  vmid: string | null
}

export interface ProxmoxTasksResponse {
  node: string
  tasks: ProxmoxTask[]
}

export interface ProxmoxLogLine {
  n: number
  t: string
}

export interface ProxmoxTaskLogResponse {
  upid: string
  state: string
  exitstatus: string
  lines: ProxmoxLogLine[]
}

export interface ProxmoxSyslogResponse {
  node: string
  lines: ProxmoxLogLine[]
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

export interface ProxmoxSnapshotItem {
  name: string
  description: string
  snaptime: number | null
  vmstate: boolean
  parent: string | null
  is_current: boolean
}

export interface ProxmoxSnapshotsResponse {
  node: string
  kind: GuestKind
  vmid: number
  snapshots: ProxmoxSnapshotItem[]
}

export interface ProxmoxBackupJobItem {
  upid: string
  vmid: string | null
  guest_name?: string | null
  status: string
  state: "running" | "stopped"
  starttime: number
  endtime: number | null
  duration_seconds: number | null
  size_bytes: number | null
  storage: string | null
  volid?: string | null
  ok: boolean
}

export interface ProxmoxBackupsResponse {
  node: string
  stale_threshold_hours: number
  last_success_timestamp: number | null
  age_hours: number | null
  stale: boolean
  total_recent: number
  failed_recent: number
  jobs: ProxmoxBackupJobItem[]
}

export interface ProxmoxDiskItem {
  devpath: string
  model: string
  serial: string
  size_bytes: number
  disk_type: string
  health: string
  wearout: number | null
  temperature_c: number | null
  used: string
}

export interface ProxmoxZfsPoolItem {
  name: string
  health: string
  size_bytes: number
  alloc_bytes: number
  free_bytes: number
  frag_percent: number | null
  degraded: boolean
}

export interface ProxmoxDisksResponse {
  node: string
  disks: ProxmoxDiskItem[]
  zfs_pools: ProxmoxZfsPoolItem[]
  has_warnings: boolean
}

export interface ProxmoxAgentInterface {
  name: string
  mac_address: string
  ip_addresses: string[]
}

export interface ProxmoxAgentFilesystem {
  name: string
  mountpoint: string
  fs_type: string
  used_bytes: number
  total_bytes: number
  used_fraction: number
}

export interface ProxmoxGuestAgentResponse {
  node: string
  vmid: number
  agent_running: boolean
  available?: boolean
  reason?: string | null
  ip_addresses: string[]
  interfaces: ProxmoxAgentInterface[]
  filesystems: ProxmoxAgentFilesystem[]
}
