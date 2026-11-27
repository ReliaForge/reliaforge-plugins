import type { ActionRiskLevel } from "@reliaforge/plugin-sdk"

export type GuestKind = "qemu" | "lxc"
export type RrdTimeframe = "hour" | "day" | "week"
export type GuestAction = "start" | "shutdown" | "reboot" | "stop"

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
