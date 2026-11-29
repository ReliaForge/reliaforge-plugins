import type { SdkLocale } from "@reliaforge/plugin-sdk"

export const storageBackupCopy = {
  en: {
    title: "Storage & Backup",
    description: "Mountpoint integrity, pool capacity, disk SMART health, and backup SLA freshness.",
    refresh: "Refresh",
    checkNow: "Check Now",
    checking: "Checking...",
    loadingTitle: "Loading storage & backup telemetry",
    errorTitle: "Failed to load storage & backup status",
    errorFallback: "Unable to query storage_backup backend.",
    unconfiguredTitle: "Storage & Backup not configured",
    unconfiguredDescription:
      "Configure mountpoints_json, pools_json, or backup_targets_json on storage_backup, or configure the Proxmox plugin to auto-federate pools, SMART disks, and vzdump backups.",
    allHealthyBadge: "All healthy",
    unhealthyMountsBadge: "unhealthy mounts",
    degradedPoolsBadge: "degraded pools",
    diskAlertsBadge: "disk alerts",
    staleBackupsBadge: "stale backups",
    failedBackupsBadge: "failed backups",
    lastChecked: "Checked",
    tileMountpoints: "Mountpoints",
    tilePools: "Storage Pools",
    tileFreshBackups: "Fresh Backups",
    tileAttentionBackups: "Stale / Failed Backups",
    healthyWord: "healthy",
    unhealthyWord: "unhealthy",
    degradedWord: "degraded",
    freshWord: "fresh",
    staleWord: "stale",
    failedWord: "failed",
    noneConfiguredWord: "Not configured",
    diskAlertsWord: "disk alerts",
    tabMounts: "Mountpoints",
    tabPools: "Storage Pools",
    tabBackups: "Backup SLA",
    searchMounts: "Search mountpoints, paths, kinds...",
    searchPools: "Search storage pools, nodes, backends...",
    searchDisks: "Search nodes, devices, models, SMART...",
    searchBackups: "Search backup targets, nodes, snapshots...",
    emptyMounts: "No mountpoints configured",
    emptyMountsHint:
      "Set RELIAFORGE_STORAGE_BACKUP_MOUNTPOINTS_JSON to monitor host NFS, SMB, ZFS, or local mountpoints.",
    emptyPools: "No storage pools configured",
    emptyPoolsHint:
      "Set RELIAFORGE_STORAGE_BACKUP_POOLS_JSON or configure Proxmox to auto-federate cluster storage pools and SMART disk health.",
    emptyBackups: "No backup targets configured",
    emptyBackupsHint:
      "Set RELIAFORGE_STORAGE_BACKUP_BACKUP_TARGETS_JSON, configure Proxmox for vzdump SLAs, or run Backup Verify.",
    openProxmoxLink: "Open Proxmox",
    openBackupVerifyLink: "Open Backup Verify",
    disksSectionTitle: "Physical Disks & SMART Health",
    disksCountUnit: "disks",
    colName: "Name",
    colSource: "Source",
    colKind: "Kind",
    colPath: "Path",
    colIntegrity: "Mounted / Sentinel",
    colCapacity: "Capacity",
    colStatus: "Status",
    colBackend: "Backend",
    colPoolState: "State",
    colScrub: "Scrub",
    colLastScrub: "Last Scrub",
    colSnapshot: "Last Snapshot",
    colLastSuccess: "Last Success",
    colSlaWindow: "Age / SLA",
    colSize: "Size",
    colNode: "Node",
    colDevice: "Device",
    colModel: "Model",
    colDiskType: "Type",
    colSmart: "SMART",
    colWearout: "Wearout",
    colTemp: "Temp",
    sourceLocal: "Local",
    sourceProxmox: "Proxmox",
    mountedYes: "Mounted",
    mountedNo: "Unmounted",
    sentinelOk: "Sentinel OK",
    sentinelMissing: "Sentinel Missing",
    nonEmptyOk: "Non-empty",
    emptyDir: "Empty",
    errorsSuffix: "errors",
    sheetMountTitle: "Mountpoint Diagnostics",
    sheetPoolTitle: "Storage Pool Diagnostics",
    sheetBackupTitle: "Backup SLA Diagnostics",
    sheetDiskTitle: "Physical Disk SMART Diagnostics",
    fieldTargetId: "Target ID",
    fieldSource: "Source",
    fieldNode: "Node",
    fieldPath: "Path",
    fieldKind: "Kind",
    fieldBackend: "Backend",
    fieldMounted: "Mounted",
    fieldSentinel: "Sentinel Check",
    fieldNonEmpty: "Directory Content",
    fieldCapacity: "Capacity",
    fieldPoolState: "Pool State",
    fieldScrub: "Scrub Status",
    fieldLastScrub: "Last Scrub",
    fieldErrorCount: "Error Count",
    fieldSnapshotId: "Last Snapshot ID",
    fieldLastSuccess: "Last Success",
    fieldAgeSla: "Age / SLA Window",
    fieldSize: "Size",
    fieldCheckedAt: "Checked At",
    fieldDetail: "Diagnostic Detail",
    fieldDevice: "Device Path",
    fieldModel: "Model",
    fieldDiskType: "Disk Type",
    fieldSmartHealth: "SMART Health",
    fieldWearout: "Wearout Remaining",
    fieldTemp: "Temperature",
    fieldUsedFor: "Usage / Role",
    yes: "Yes",
    no: "No",
    close: "Close",
    backupKindLabels: {
      directory: "directory",
      manifest: "manifest",
      http: "HTTP",
      proxmox_vzdump: "PVE vzdump",
    } as Record<string, string>,
    poolBackendLabels: {
      zfs: "ZFS",
      btrfs: "BTRFS",
      mdadm: "MDADM",
      local: "Local",
      http: "HTTP",
      proxmox: "PVE",
    } as Record<string, string>,
    statusLabels: {
      healthy: "Healthy",
      warning: "Warning",
      danger: "Critical",
      unmounted: "Unmounted",
      sentinel_missing: "Sentinel Missing",
      critical: "Critical",
      error: "Error",
      online: "Online",
      degraded: "Degraded",
      faulted: "Faulted",
      offline: "Offline",
      unknown: "Unknown",
      in_progress: "In Progress",
      errors: "Errors",
      fresh: "Fresh",
      stale: "Stale",
      failed: "Failed",
      missing: "Missing",
      passed: "Passed",
      ok: "OK",
    } as Record<string, string>,
  },
  zh: {
    title: "存储与备份",
    description: "监控挂载点完整性、存储池与磁盘 SMART 健康度及备份 SLA 新鲜度。",
    refresh: "刷新",
    checkNow: "立即检查",
    checking: "检查中...",
    loadingTitle: "加载存储与备份状态",
    errorTitle: "存储与备份加载失败",
    errorFallback: "无法访问 storage_backup 后端接口。",
    unconfiguredTitle: "存储与备份未配置",
    unconfiguredDescription:
      "请在 storage_backup 中配置 mountpoints_json、pools_json 或 backup_targets_json，或启用并配置 Proxmox 插件以自动聚合存储池、磁盘 SMART 与 vzdump 备份。",
    allHealthyBadge: "全部健康",
    unhealthyMountsBadge: "挂载异常",
    degradedPoolsBadge: "存储池降级",
    diskAlertsBadge: "块磁盘告警",
    staleBackupsBadge: "备份过期",
    failedBackupsBadge: "备份失败",
    lastChecked: "检查时间",
    tileMountpoints: "挂载点",
    tilePools: "存储池",
    tileFreshBackups: "正常备份",
    tileAttentionBackups: "过期 / 失败备份",
    healthyWord: "健康",
    unhealthyWord: "异常",
    degradedWord: "降级",
    freshWord: "新鲜",
    staleWord: "过期",
    failedWord: "失败",
    noneConfiguredWord: "未配置",
    diskAlertsWord: "项磁盘告警",
    tabMounts: "挂载点",
    tabPools: "存储池",
    tabBackups: "备份 SLA",
    searchMounts: "搜索挂载点、路径或类型...",
    searchPools: "搜索存储池、节点或后端...",
    searchDisks: "搜索节点、设备、型号或 SMART...",
    searchBackups: "搜索备份目标、节点或快照...",
    emptyMounts: "未配置挂载点",
    emptyMountsHint:
      "请配置环境变量 RELIAFORGE_STORAGE_BACKUP_MOUNTPOINTS_JSON 以监控主机 NFS、SMB、ZFS 或本地挂载点。",
    emptyPools: "未配置存储池",
    emptyPoolsHint:
      "请配置 pools_json，或启用并配置 Proxmox 插件以自动聚合存储池容量与物理磁盘 SMART 健康度。",
    emptyBackups: "未配置备份目标",
    emptyBackupsHint:
      "请配置 backup_targets_json、启用 Proxmox 自动跟踪 vzdump 备份 SLA，或前往「备份校验」执行本地校验。",
    openProxmoxLink: "前往 Proxmox",
    openBackupVerifyLink: "前往备份校验",
    disksSectionTitle: "物理磁盘与 SMART 健康",
    disksCountUnit: "块磁盘",
    colName: "名称",
    colSource: "来源",
    colKind: "类型",
    colPath: "路径",
    colIntegrity: "挂载 / 哨兵",
    colCapacity: "容量",
    colStatus: "状态",
    colBackend: "后端",
    colPoolState: "池状态",
    colScrub: "校验",
    colLastScrub: "上次校验",
    colSnapshot: "最新快照",
    colLastSuccess: "上次成功",
    colSlaWindow: "耗时 / SLA",
    colSize: "大小",
    colNode: "节点",
    colDevice: "设备",
    colModel: "型号",
    colDiskType: "介质",
    colSmart: "SMART",
    colWearout: "剩余寿命",
    colTemp: "温度",
    sourceLocal: "本地",
    sourceProxmox: "Proxmox",
    mountedYes: "已挂载",
    mountedNo: "未挂载",
    sentinelOk: "哨兵正常",
    sentinelMissing: "哨兵缺失",
    nonEmptyOk: "非空",
    emptyDir: "空目录",
    errorsSuffix: "个错误",
    sheetMountTitle: "挂载点诊断详情",
    sheetPoolTitle: "存储池诊断详情",
    sheetBackupTitle: "备份 SLA 诊断详情",
    sheetDiskTitle: "物理磁盘 SMART 诊断详情",
    fieldTargetId: "目标 ID",
    fieldSource: "数据来源",
    fieldNode: "所属节点",
    fieldPath: "路径",
    fieldKind: "类型",
    fieldBackend: "后端",
    fieldMounted: "已挂载",
    fieldSentinel: "哨兵检测",
    fieldNonEmpty: "目录内容",
    fieldCapacity: "容量使用",
    fieldPoolState: "池状态",
    fieldScrub: "校验状态",
    fieldLastScrub: "上次校验",
    fieldErrorCount: "错误计数",
    fieldSnapshotId: "最新快照",
    fieldLastSuccess: "上次成功时间",
    fieldAgeSla: "已过时间 / SLA 窗口",
    fieldSize: "大小",
    fieldCheckedAt: "检查时间",
    fieldDetail: "诊断信息",
    fieldDevice: "设备路径",
    fieldModel: "磁盘型号",
    fieldDiskType: "介质类型",
    fieldSmartHealth: "SMART 状态",
    fieldWearout: "剩余寿命",
    fieldTemp: "当前温度",
    fieldUsedFor: "用途",
    yes: "是",
    no: "否",
    close: "关闭",
    backupKindLabels: {
      directory: "目录",
      manifest: "清单",
      http: "HTTP",
      proxmox_vzdump: "PVE vzdump",
    } as Record<string, string>,
    poolBackendLabels: {
      zfs: "ZFS",
      btrfs: "BTRFS",
      mdadm: "MDADM",
      local: "本地",
      http: "HTTP",
      proxmox: "PVE",
    } as Record<string, string>,
    statusLabels: {
      healthy: "健康",
      warning: "告警",
      danger: "严重",
      unmounted: "未挂载",
      sentinel_missing: "哨兵缺失",
      critical: "严重",
      error: "异常",
      online: "在线",
      degraded: "降级",
      faulted: "故障",
      offline: "离线",
      unknown: "未知",
      in_progress: "校验中",
      errors: "校验错误",
      fresh: "新鲜",
      stale: "已过期",
      failed: "失败",
      missing: "缺失",
      passed: "正常",
      ok: "正常",
    } as Record<string, string>,
  },
} as const

export function getStorageBackupCopy(locale: SdkLocale) {
  return storageBackupCopy[locale]
}

export function localizeSmartHealth(health: string, locale: SdkLocale): string {
  if (locale !== "zh") return health
  const norm = health.trim().toLowerCase()
  if (norm === "passed" || norm === "ok" || norm === "healthy") return "正常"
  if (norm === "failed" || norm === "failing" || norm === "error") return "故障"
  if (norm === "unknown") return "未知"
  return health
}

function translateCompositePoolReason(segment: string): string {
  const trimmed = segment.trim()
  const stateMatch = /^state=(.+)$/i.exec(trimmed)
  if (stateMatch) {
    const key = stateMatch[1].trim().toLowerCase()
    const mapped = storageBackupCopy.zh.statusLabels[key] ?? stateMatch[1].trim()
    return `状态=${mapped}`
  }
  if (/^scrub errors$/i.test(trimmed)) return "校验错误"
  const errCountMatch = /^error_count=(\d+)$/i.exec(trimmed)
  if (errCountMatch) return `错误计数=${errCountMatch[1]}`
  const usageMatch = /^usage\s+([\d.]+)%\s*>=\s*([\d.]+)%$/i.exec(trimmed)
  if (usageMatch) return `使用率 ${usageMatch[1]}% ≥ ${usageMatch[2]}%`
  return trimmed
}

export function localizeStorageDetail(detail: string, locale: SdkLocale): string {
  if (locale !== "zh" || !detail) return detail

  let match = /^Mounted \(([\d.]+)% used\)$/i.exec(detail)
  if (match) return `已挂载（已用 ${match[1]}%）`

  const exactMap: Record<string, string> = {
    "Mountpoint directory does not exist": "挂载点目录不存在",
    "Directory is not an active mountpoint": "目录未处于挂载状态",
    "Mountpoint directory is empty": "挂载点目录为空",
    "Sentinel path traverses outside mountpoint": "哨兵文件路径越界",
    "Pool path does not exist": "存储池路径不存在",
    "Backup reported failed status": "备份任务报告失败",
    "No successful backup snapshot recorded": "未记录到成功的备份快照",
    "Backup directory does not exist": "备份目录不存在",
    "Backup manifest file not found": "备份清单文件不存在",
    "No recent vzdump jobs recorded": "近期无 vzdump 备份任务",
  }
  if (exactMap[detail]) return exactMap[detail]

  match = /^Sentinel file missing:\s*(.+)$/i.exec(detail)
  if (match) return `缺少哨兵文件：${match[1]}`

  match = /^Usage ([\d.]+)% >= critical ([\d.]+)%$/i.exec(detail)
  if (match) return `使用率 ${match[1]}% ≥ 严重阈值 ${match[2]}%`

  match = /^Usage ([\d.]+)% >= warning ([\d.]+)%$/i.exec(detail)
  if (match) return `使用率 ${match[1]}% ≥ 告警阈值 ${match[2]}%`

  match = /^Mountpoint check failed \((.+)\)$/i.exec(detail)
  if (match) return `挂载点检查失败（${match[1]}）`

  match = /^Pool (\w+) \(([\d.]+)% used\)$/i.exec(detail)
  if (match) {
    const st = storageBackupCopy.zh.statusLabels[match[1].toLowerCase()] ?? match[1]
    return `存储池${st}（已用 ${match[2]}%）`
  }

  match = /^Pool inspection failed \((.+)\)$/i.exec(detail)
  if (match) return `存储池检查失败（${match[1]}）`

  match = /^Pool HTTP check failed \((.+)\)$/i.exec(detail)
  if (match) return `存储池 HTTP 检查失败（${match[1]}）`

  match = /^PVE (\S+) active \(([\d.]+)% used\)$/i.exec(detail)
  if (match) return `PVE ${match[1]} 在线（已用 ${match[2]}%）`

  match = /^PVE (\S+) usage ([\d.]+)% >= ([\d.]+)%$/i.exec(detail)
  if (match) return `PVE ${match[1]} 使用率 ${match[2]}% ≥ ${match[3]}%`

  match = /^PVE (\S+) inactive$/i.exec(detail)
  if (match) return `PVE ${match[1]} 未激活`

  match = /^PVE zfspool \(([^,]+),\s*([\d.]+)% used\)$/i.exec(detail)
  if (match) return `PVE ZFS（${localizeSmartHealth(match[1], "zh")}，已用 ${match[2]}%）`

  match = /^ZFS (\S+) \(([\d.]+)% used\)$/i.exec(detail)
  if (match) {
    const key = match[1].toLowerCase()
    const label = storageBackupCopy.zh.statusLabels[key] ?? localizeSmartHealth(match[1], "zh")
    return `ZFS ${label}（已用 ${match[2]}%）`
  }

  match = /^SMART (.+)$/i.exec(detail)
  if (match) return `SMART ${localizeSmartHealth(match[1], "zh")}`

  match = /^Wearout critical:\s*(\d+)% remaining$/i.exec(detail)
  if (match) return `剩余寿命严重告警：${match[1]}%`

  match = /^Wearout warning:\s*(\d+)% remaining$/i.exec(detail)
  if (match) return `剩余寿命告警：${match[1]}%`

  match = /^Temperature critical:\s*(\d+)°C$/i.exec(detail)
  if (match) return `磁盘温度过高：${match[1]}°C`

  match = /^Temperature warning:\s*(\d+)°C$/i.exec(detail)
  if (match) return `磁盘温度偏高：${match[1]}°C`

  match = /^Latest backup within SLA \(([\d.]+)h <= ([\d.]+)h\)$/i.exec(detail)
  if (match) return `最近备份符合 SLA（${match[1]}h ≤ ${match[2]}h）`

  match = /^Backup age ([\d.]+)h exceeds SLA ([\d.]+)h$/i.exec(detail)
  if (match) return `备份已过 ${match[1]}h，超过 SLA 窗口 ${match[2]}h`

  match = /^Backup size (\d+) < minimum (\d+) bytes$/i.exec(detail)
  if (match) return `备份大小 ${match[1]} < 最小要求 ${match[2]} 字节`

  match = /^No backup artifacts matching '(.+)'$/i.exec(detail)
  if (match) return `未找到匹配 '${match[1]}' 的备份文件`

  match = /^Backup directory scan failed \((.+)\)$/i.exec(detail)
  if (match) return `备份目录扫描失败（${match[1]}）`

  match = /^Invalid backup manifest \((.+)\)$/i.exec(detail)
  if (match) return `备份清单格式无效（${match[1]}）`

  match = /^Backup HTTP check failed \((.+)\)$/i.exec(detail)
  if (match) return `备份 HTTP 检查失败（${match[1]}）`

  match = /^(\d+) recent jobs,\s*(\d+) failed(?:\s*·\s*latest:\s*(.+))?$/i.exec(detail)
  if (match) {
    const base = `近期 ${match[1]} 次任务，${match[2]} 次失败`
    return match[3] ? `${base} · 最新：${match[3]}` : base
  }

  if (detail.includes("state=") || detail.includes("scrub errors") || detail.includes("error_count=")) {
    return detail.split(";").map(translateCompositePoolReason).join("；")
  }

  return detail
}

export function formatDiskAlerts(
  count: number,
  locale: SdkLocale,
  variant: "badge" | "detail" = "badge",
): string {
  if (locale === "zh") {
    return variant === "detail"
      ? `${count} ${storageBackupCopy.zh.diskAlertsWord}`
      : `${count} ${storageBackupCopy.zh.diskAlertsBadge}`
  }
  return count === 1 ? "1 disk alert" : `${count} disk alerts`
}

export function formatCheckNotice(
  locale: SdkLocale,
  counts: { mounts: number; pools: number; disks: number; backups: number; issues: number },
): string {
  if (locale === "zh") {
    return `已完成巡检：${counts.mounts} 个挂载点、${counts.pools} 个存储池、${counts.disks} 块磁盘、${counts.backups} 项备份（${counts.issues} 项关注）`
  }
  return `Checked ${counts.mounts} mounts, ${counts.pools} pools, ${counts.disks} disks, ${counts.backups} backups (${counts.issues} issues)`
}
