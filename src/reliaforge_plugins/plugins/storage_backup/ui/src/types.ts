import type { ActionRiskLevel } from "@reliaforge/plugin-sdk"

export type MountKind = "nfs" | "smb" | "zfs" | "local"
export type MountStatus = "healthy" | "warning" | "unmounted" | "sentinel_missing" | "critical" | "error"
export type SourceKind = "local" | "proxmox"
export type PoolBackend = "zfs" | "btrfs" | "mdadm" | "local" | "http" | "proxmox"
export type PoolState = "online" | "degraded" | "faulted" | "offline" | "unknown"
export type ScrubStatus = "healthy" | "in_progress" | "errors" | "unknown"
export type PoolStatus = "healthy" | "warning" | "degraded" | "error"
export type DiskStatus = "healthy" | "warning" | "danger"
export type BackupKind = "directory" | "manifest" | "http" | "proxmox_vzdump"
export type BackupStatus = "fresh" | "stale" | "failed" | "missing"

export interface StorageAttentionItem {
  id: string
  kind: "mount" | "pool" | "backup"
  target: string
  severity: "warning" | "danger"
  detail: string
}

export interface StorageBackupSummaryResponse {
  configured: boolean
  mounts_total: number
  mounts_healthy: number
  mounts_unhealthy: number
  pools_total: number
  pools_degraded: number
  backups_total: number
  backups_fresh: number
  backups_stale: number
  backups_failed: number
  issues: StorageAttentionItem[]
}

export interface MountpointHealth {
  id: string
  name: string
  path: string
  kind: MountKind
  mounted: boolean
  sentinel_ok: boolean
  non_empty: boolean
  total_bytes: number
  used_bytes: number
  free_bytes: number
  used_percent: number
  status: MountStatus
  detail: string
  checked_at: string | null
}

export interface StoragePoolHealth {
  id: string
  name: string
  backend: PoolBackend
  source?: SourceKind
  node?: string | null
  state: PoolState
  scrub_status: ScrubStatus
  last_scrub_at: string | null
  error_count: number
  total_bytes: number
  used_bytes: number
  free_bytes: number
  used_percent: number
  status: PoolStatus
  detail: string
  checked_at: string | null
}

export interface DiskSmartHealth {
  id: string
  node: string
  devpath: string
  model: string
  disk_type: string
  size_bytes: number
  health: string
  wearout: number | null
  temperature_c: number | null
  used: string
  status: DiskStatus
  detail: string
}

export interface BackupSlaStatus {
  id: string
  name: string
  kind: BackupKind
  source?: SourceKind
  node?: string | null
  last_snapshot_id: string
  last_success_at: string | null
  age_hours: number | null
  max_age_hours: number
  size_bytes: number | null
  status: BackupStatus
  detail: string
  checked_at: string | null
}

export interface StorageBackupSnapshotResponse {
  configured: boolean
  last_checked_at: string | null
  summary: StorageBackupSummaryResponse
  mounts: MountpointHealth[]
  pools: StoragePoolHealth[]
  backups: BackupSlaStatus[]
  disks?: DiskSmartHealth[]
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
