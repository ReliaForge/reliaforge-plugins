import {
  Badge,
  Button,
  DataTable,
  PageHeader,
  PluginLink,
  RelativeTime,
  Sheet,
  StatGrid,
  StatTile,
  StatePanel,
  Status,
  apiFetch,
  useLocale,
  type DataTableColumn,
  type PluginPageProps,
  type StatusTone,
} from "@reliaforge/plugin-sdk"
import { Archive, Cpu, Database, HardDrive, Play, RefreshCw } from "lucide-react"
import { useCallback, useEffect, useMemo, useState } from "react"
import {
  formatCheckNotice,
  formatDiskAlerts,
  getStorageBackupCopy,
  localizeSmartHealth,
  localizeStorageDetail,
} from "./i18n"
import type {
  BackupSlaStatus,
  DiskSmartHealth,
  MountpointHealth,
  SourceKind,
  StorageBackupSnapshotResponse,
  StoragePoolHealth,
} from "./types"

type StorageTab = "mounts" | "pools" | "backups"

type DiagnosticSelection =
  | { kind: "mount"; item: MountpointHealth }
  | { kind: "pool"; item: StoragePoolHealth }
  | { kind: "disk"; item: DiskSmartHealth }
  | { kind: "backup"; item: BackupSlaStatus }

const EMPTY_SUMMARY = {
  configured: false,
  mounts_total: 0,
  mounts_healthy: 0,
  mounts_unhealthy: 0,
  pools_total: 0,
  pools_degraded: 0,
  backups_total: 0,
  backups_fresh: 0,
  backups_stale: 0,
  backups_failed: 0,
  issues: [],
}

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B"
  const units = ["B", "KiB", "MiB", "GiB", "TiB"]
  let value = bytes
  let idx = 0
  while (value >= 1024 && idx < units.length - 1) {
    value /= 1024
    idx += 1
  }
  return `${value >= 10 || idx === 0 ? value.toFixed(1) : value.toFixed(2)} ${units[idx]}`
}

function statusToneFor(value: string): StatusTone {
  const norm = value.trim().toLowerCase()
  if (
    norm === "healthy" ||
    norm === "online" ||
    norm === "fresh" ||
    norm === "passed" ||
    norm === "ok"
  ) {
    return "success"
  }
  if (norm === "warning" || norm === "stale" || norm === "in_progress") return "warning"
  if (norm === "unknown") return "neutral"
  return "danger"
}

function wearoutToneFor(wearout: number): "success" | "warning" | "danger" {
  if (wearout <= 15) return "danger"
  if (wearout <= 35) return "warning"
  return "success"
}

function CapacityBar({
  totalBytes,
  usedBytes,
  usedPercent,
  status,
}: {
  totalBytes: number
  usedBytes: number
  usedPercent: number
  status: string
}) {
  if (totalBytes <= 0) {
    return <span className="font-mono text-xs text-muted">—</span>
  }
  const clamped = Math.max(0, Math.min(100, usedPercent))
  const tone = statusToneFor(status)
  const barColor =
    tone === "danger" ? "bg-danger" : tone === "warning" ? "bg-warning" : "bg-accent"
  return (
    <div className="min-w-[9rem] space-y-1 text-[11px] tabular-nums">
      <div className="flex items-center gap-2">
        <span className="h-1.5 flex-1 overflow-hidden rounded-sm bg-neutral-soft">
          <span className={`block h-full ${barColor}`} style={{ width: `${clamped}%` }} />
        </span>
        <span className="shrink-0 font-mono font-medium text-ink">{clamped.toFixed(1)}%</span>
      </div>
      <div className="font-mono text-muted">
        {formatBytes(usedBytes)} / {formatBytes(totalBytes)}
      </div>
    </div>
  )
}

function DetailRow({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div className="flex items-start justify-between gap-4 border-b border-line/60 py-2 text-xs last:border-b-0">
      <span className="shrink-0 font-medium text-muted">{label}</span>
      <span className="text-right font-mono text-ink break-all">{value}</span>
    </div>
  )
}

function SourcePill({
  source,
  copy,
}: {
  source?: SourceKind
  copy: ReturnType<typeof getStorageBackupCopy>
}) {
  const isProxmox = source === "proxmox"
  return (
    <Badge tone={isProxmox ? "info" : "neutral"}>
      {isProxmox ? copy.sourceProxmox : copy.sourceLocal}
    </Badge>
  )
}

const LINK_PILL_CLASS =
  "inline-flex items-center gap-1.5 rounded-md border border-line bg-panel px-3 py-1.5 text-xs font-medium text-ink transition-colors hover:border-accent hover:text-accent"

export function StorageBackupPage(_props: PluginPageProps) {
  const { locale } = useLocale()
  const copy = getStorageBackupCopy(locale)

  const [snapshot, setSnapshot] = useState<StorageBackupSnapshotResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [checking, setChecking] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [tab, setTab] = useState<StorageTab | null>(null)
  const [selected, setSelected] = useState<DiagnosticSelection | null>(null)

  const loadSnapshot = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const payload = await apiFetch<StorageBackupSnapshotResponse>(
        "/plugins/storage_backup/snapshot",
      )
      setSnapshot(payload)
    } catch (err) {
      setError(err instanceof Error ? err.message : copy.errorFallback)
    } finally {
      setLoading(false)
    }
  }, [copy.errorFallback])

  useEffect(() => {
    void loadSnapshot()
  }, [loadSnapshot])

  const handleCheckNow = useCallback(async () => {
    setChecking(true)
    setError(null)
    try {
      const payload = await apiFetch<StorageBackupSnapshotResponse>(
        "/plugins/storage_backup/snapshot?refresh=true",
      )
      setSnapshot(payload)
      setNotice(
        formatCheckNotice(locale, {
          mounts: payload.mounts.length,
          pools: payload.pools.length,
          disks: payload.disks?.length ?? 0,
          backups: payload.backups.length,
          issues: payload.summary.issues.length,
        }),
      )
    } catch (err) {
      setError(err instanceof Error ? err.message : copy.errorFallback)
    } finally {
      setChecking(false)
    }
  }, [copy.errorFallback, locale])

  const renderStatus = useCallback(
    (value: string) => {
      const norm = value.trim().toLowerCase()
      return (
        <Status
          value={value}
          tone={statusToneFor(value)}
          label={copy.statusLabels[norm] ?? copy.statusLabels[value] ?? value}
        />
      )
    },
    [copy.statusLabels],
  )

  const mountColumns = useMemo<DataTableColumn<MountpointHealth>[]>(
    () => [
      {
        id: "name",
        header: copy.colName,
        minWidth: "9rem",
        truncate: true,
        accessor: (row) => row.name,
        cell: (row) => (
          <div className="flex min-w-0 items-center gap-1.5">
            <HardDrive className="h-3.5 w-3.5 shrink-0 text-accent" aria-hidden="true" />
            <span className="truncate font-semibold text-ink">{row.name}</span>
          </div>
        ),
      },
      {
        id: "kind",
        header: copy.colKind,
        width: "5.5rem",
        nowrap: true,
        accessor: (row) => row.kind,
        cell: (row) => <Badge tone="neutral">{row.kind.toUpperCase()}</Badge>,
      },
      {
        id: "path",
        header: copy.colPath,
        minWidth: "10rem",
        truncate: true,
        hideBelow: "md",
        accessor: (row) => row.path,
        cell: (row) => <span className="font-mono text-xs text-muted">{row.path}</span>,
      },
      {
        id: "integrity",
        header: copy.colIntegrity,
        minWidth: "11rem",
        nowrap: true,
        accessor: (row) => `${row.mounted}-${row.sentinel_ok}-${row.non_empty}`,
        cell: (row) => (
          <div className="inline-flex flex-wrap items-center gap-1.5">
            <Badge tone={row.mounted ? "success" : "danger"}>
              {row.mounted ? copy.mountedYes : copy.mountedNo}
            </Badge>
            <Badge tone={row.sentinel_ok ? "neutral" : "danger"}>
              {row.sentinel_ok ? copy.sentinelOk : copy.sentinelMissing}
            </Badge>
          </div>
        ),
      },
      {
        id: "capacity",
        header: copy.colCapacity,
        minWidth: "10rem",
        accessor: (row) => row.used_percent,
        cell: (row) => (
          <CapacityBar
            totalBytes={row.total_bytes}
            usedBytes={row.used_bytes}
            usedPercent={row.used_percent}
            status={row.status}
          />
        ),
      },
      {
        id: "status",
        header: copy.colStatus,
        width: "8rem",
        nowrap: true,
        accessor: (row) => row.status,
        cell: (row) => renderStatus(row.status),
      },
    ],
    [copy, renderStatus],
  )

  const poolColumns = useMemo<DataTableColumn<StoragePoolHealth>[]>(
    () => [
      {
        id: "name",
        header: copy.colName,
        minWidth: "10rem",
        truncate: true,
        accessor: (row) => `${row.name} ${row.node ?? ""}`,
        cell: (row) => (
          <div className="flex min-w-0 items-center gap-1.5">
            <Database className="h-3.5 w-3.5 shrink-0 text-accent" aria-hidden="true" />
            <span className="truncate font-semibold text-ink">{row.name}</span>
          </div>
        ),
      },
      {
        id: "source",
        header: copy.colSource,
        width: "6.5rem",
        nowrap: true,
        accessor: (row) => row.source ?? "local",
        cell: (row) => <SourcePill source={row.source} copy={copy} />,
      },
      {
        id: "backend",
        header: copy.colBackend,
        width: "5.5rem",
        nowrap: true,
        accessor: (row) => row.backend,
        cell: (row) => (
          <Badge tone="neutral">
            {copy.poolBackendLabels[row.backend] ?? row.backend.toUpperCase()}
          </Badge>
        ),
      },
      {
        id: "state",
        header: copy.colPoolState,
        width: "6.5rem",
        nowrap: true,
        accessor: (row) => row.state,
        cell: (row) => renderStatus(row.state),
      },
      {
        id: "scrub",
        header: copy.colScrub,
        minWidth: "7.5rem",
        nowrap: true,
        hideBelow: "md",
        accessor: (row) => row.scrub_status,
        cell: (row) => (
          <div className="inline-flex items-center gap-1.5">
            {row.source === "proxmox" && row.scrub_status === "unknown" ? (
              <span className="font-mono text-xs text-muted">—</span>
            ) : (
              renderStatus(row.scrub_status)
            )}
            {row.error_count > 0 ? (
              <Badge tone="danger" className="tabular-nums">
                {row.error_count} {copy.errorsSuffix}
              </Badge>
            ) : null}
          </div>
        ),
      },
      {
        id: "last_scrub",
        header: copy.colLastScrub,
        width: "7.5rem",
        nowrap: true,
        hideBelow: "lg",
        accessor: (row) => row.last_scrub_at ?? "",
        cell: (row) => <RelativeTime value={row.last_scrub_at} className="text-xs text-muted" />,
      },
      {
        id: "capacity",
        header: copy.colCapacity,
        minWidth: "10rem",
        accessor: (row) => row.used_percent,
        cell: (row) => (
          <CapacityBar
            totalBytes={row.total_bytes}
            usedBytes={row.used_bytes}
            usedPercent={row.used_percent}
            status={row.status}
          />
        ),
      },
      {
        id: "status",
        header: copy.colStatus,
        width: "7rem",
        nowrap: true,
        accessor: (row) => row.status,
        cell: (row) => renderStatus(row.status),
      },
    ],
    [copy, renderStatus],
  )

  const diskColumns = useMemo<DataTableColumn<DiskSmartHealth>[]>(
    () => [
      {
        id: "node",
        header: copy.colNode,
        width: "6.5rem",
        nowrap: true,
        accessor: (row) => row.node,
        cell: (row) => <Badge tone="info">{row.node}</Badge>,
      },
      {
        id: "devpath",
        header: copy.colDevice,
        minWidth: "8.5rem",
        nowrap: true,
        accessor: (row) => `${row.devpath} ${row.used}`,
        cell: (row) => (
          <div className="flex items-center gap-1.5">
            <Cpu className="h-3.5 w-3.5 shrink-0 text-muted" aria-hidden="true" />
            <span className="font-mono text-xs font-medium text-ink">{row.devpath}</span>
            {row.used ? <Badge tone="neutral">{row.used}</Badge> : null}
          </div>
        ),
      },
      {
        id: "model",
        header: copy.colModel,
        minWidth: "10rem",
        truncate: true,
        accessor: (row) => row.model,
        cell: (row) => <span className="truncate text-xs text-ink">{row.model || "—"}</span>,
      },
      {
        id: "disk_type",
        header: copy.colDiskType,
        width: "5rem",
        nowrap: true,
        hideBelow: "sm",
        accessor: (row) => row.disk_type,
        cell: (row) => <Badge tone="neutral">{row.disk_type.toUpperCase()}</Badge>,
      },
      {
        id: "size",
        header: copy.colSize,
        width: "6.5rem",
        nowrap: true,
        numeric: true,
        align: "right",
        hideBelow: "md",
        accessor: (row) => row.size_bytes,
        cell: (row) => (
          <span className="font-mono text-xs tabular-nums text-muted">
            {row.size_bytes > 0 ? formatBytes(row.size_bytes) : "—"}
          </span>
        ),
      },
      {
        id: "smart",
        header: copy.colSmart,
        width: "6rem",
        nowrap: true,
        accessor: (row) => `${row.health} ${localizeSmartHealth(row.health, locale)}`,
        cell: (row) => {
          const norm = row.health.trim().toLowerCase()
          const label = localizeSmartHealth(row.health, locale)
          return <Status value={norm} tone={statusToneFor(norm)} label={label} />
        },
      },
      {
        id: "wearout",
        header: copy.colWearout,
        width: "6.5rem",
        nowrap: true,
        numeric: true,
        align: "right",
        accessor: (row) => row.wearout ?? 999,
        cell: (row) =>
          row.wearout !== null ? (
            <Badge tone={wearoutToneFor(row.wearout)} className="font-mono tabular-nums">
              {row.wearout}%
            </Badge>
          ) : (
            <span className="font-mono text-xs text-muted">—</span>
          ),
      },
      {
        id: "temperature",
        header: copy.colTemp,
        width: "5rem",
        nowrap: true,
        numeric: true,
        align: "right",
        hideBelow: "sm",
        accessor: (row) => row.temperature_c ?? -1,
        cell: (row) =>
          row.temperature_c !== null ? (
            <span
              className={`font-mono text-xs tabular-nums ${
                row.temperature_c >= 75
                  ? "font-semibold text-danger-ink"
                  : row.temperature_c >= 65
                    ? "font-semibold text-warning-ink"
                    : "text-ink"
              }`}
            >
              {row.temperature_c}°C
            </span>
          ) : (
            <span className="font-mono text-xs text-muted">—</span>
          ),
      },
      {
        id: "status",
        header: copy.colStatus,
        width: "6.5rem",
        nowrap: true,
        accessor: (row) => row.status,
        cell: (row) => renderStatus(row.status),
      },
    ],
    [copy, locale, renderStatus],
  )

  const backupColumns = useMemo<DataTableColumn<BackupSlaStatus>[]>(
    () => [
      {
        id: "name",
        header: copy.colName,
        minWidth: "9.5rem",
        truncate: true,
        accessor: (row) => `${row.name} ${row.node ?? ""}`,
        cell: (row) => (
          <div className="flex min-w-0 items-center gap-1.5">
            <Archive className="h-3.5 w-3.5 shrink-0 text-accent" aria-hidden="true" />
            <span className="truncate font-semibold text-ink">{row.name}</span>
          </div>
        ),
      },
      {
        id: "source",
        header: copy.colSource,
        width: "6.5rem",
        nowrap: true,
        accessor: (row) => row.source ?? "local",
        cell: (row) => <SourcePill source={row.source} copy={copy} />,
      },
      {
        id: "kind",
        header: copy.colKind,
        width: "6.5rem",
        nowrap: true,
        accessor: (row) => row.kind,
        cell: (row) => (
          <Badge tone="neutral">{copy.backupKindLabels[row.kind] ?? row.kind}</Badge>
        ),
      },
      {
        id: "snapshot",
        header: copy.colSnapshot,
        minWidth: "9rem",
        truncate: true,
        accessor: (row) => row.last_snapshot_id,
        cell: (row) => (
          <span className="font-mono text-xs text-ink">{row.last_snapshot_id || "—"}</span>
        ),
      },
      {
        id: "last_success",
        header: copy.colLastSuccess,
        width: "8rem",
        nowrap: true,
        hideBelow: "md",
        accessor: (row) => row.last_success_at ?? "",
        cell: (row) => <RelativeTime value={row.last_success_at} className="text-xs text-muted" />,
      },
      {
        id: "sla",
        header: copy.colSlaWindow,
        width: "8rem",
        nowrap: true,
        accessor: (row) => row.age_hours ?? Number.MAX_SAFE_INTEGER,
        cell: (row) => (
          <span className="font-mono text-xs tabular-nums text-ink">
            {row.age_hours !== null ? `${row.age_hours.toFixed(1)}h` : "—"} / {row.max_age_hours}h
          </span>
        ),
      },
      {
        id: "size",
        header: copy.colSize,
        width: "6.5rem",
        nowrap: true,
        numeric: true,
        align: "right",
        hideBelow: "lg",
        accessor: (row) => row.size_bytes ?? -1,
        cell: (row) => (
          <span className="font-mono text-xs tabular-nums text-muted">
            {row.size_bytes !== null ? formatBytes(row.size_bytes) : "—"}
          </span>
        ),
      },
      {
        id: "status",
        header: copy.colStatus,
        width: "6.5rem",
        nowrap: true,
        accessor: (row) => row.status,
        cell: (row) => renderStatus(row.status),
      },
    ],
    [copy, renderStatus],
  )

  if (loading && !snapshot) {
    return <StatePanel kind="loading" title={copy.loadingTitle} />
  }

  if (error && !snapshot) {
    return (
      <StatePanel
        kind="error"
        title={copy.errorTitle}
        description={error}
        onRetry={loadSnapshot}
      />
    )
  }

  if (snapshot && !snapshot.configured) {
    return (
      <div className="space-y-4">
        <PageHeader
          title={copy.title}
          actions={
            <Button
              type="button"
              variant="secondary"
              size="small"
              disabled={loading}
              onClick={() => void loadSnapshot()}
              className="h-8 w-8 p-0"
              aria-label={copy.refresh}
              title={copy.refresh}
            >
              <RefreshCw
                className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`}
                aria-hidden="true"
              />
            </Button>
          }
        />
        <StatePanel
          kind="empty"
          title={copy.unconfiguredTitle}
          description={copy.unconfiguredDescription}
          action={
            <div className="flex flex-wrap items-center justify-center gap-2">
              <PluginLink pluginId="proxmox" to="" className={LINK_PILL_CLASS}>
                {copy.openProxmoxLink}
              </PluginLink>
              <PluginLink pluginId="backup_verify" to="" className={LINK_PILL_CLASS}>
                {copy.openBackupVerifyLink}
              </PluginLink>
            </div>
          }
        />
      </div>
    )
  }

  const summary = snapshot?.summary ?? EMPTY_SUMMARY
  const mounts = snapshot?.mounts ?? []
  const pools = snapshot?.pools ?? []
  const disks = snapshot?.disks ?? []
  const backups = snapshot?.backups ?? []

  const disksDanger = disks.filter((d) => d.status === "danger").length
  const disksWarning = disks.filter((d) => d.status === "warning").length
  const diskAlertsCount = disksDanger + disksWarning
  const poolsWarningCount = pools.filter((p) => p.status === "warning").length
  const totalMonitored = mounts.length + pools.length + disks.length + backups.length

  const activeTab: StorageTab =
    tab ??
    (mounts.length > 0
      ? "mounts"
      : pools.length > 0 || disks.length > 0
        ? "pools"
        : backups.length > 0
          ? "backups"
          : "mounts")

  const mountsTileTone =
    summary.mounts_total === 0
      ? "default"
      : summary.mounts_unhealthy > 0
        ? "danger"
        : "default"
  const mountsTileDetail =
    summary.mounts_total === 0
      ? copy.noneConfiguredWord
      : summary.mounts_unhealthy > 0
        ? `${summary.mounts_unhealthy} ${copy.unhealthyWord}`
        : `${summary.mounts_healthy} ${copy.healthyWord}`

  const poolsHealthyCount = Math.max(0, summary.pools_total - summary.pools_degraded)
  const poolsTileValue =
    summary.pools_total > 0
      ? `${poolsHealthyCount}/${summary.pools_total}`
      : disks.length > 0
        ? `${disks.length - diskAlertsCount}/${disks.length}`
        : "—"
  const poolsTileTone =
    summary.pools_total === 0 && disks.length === 0
      ? "default"
      : summary.pools_degraded > 0 || disksDanger > 0
        ? "danger"
        : poolsWarningCount > 0 || disksWarning > 0
          ? "warning"
          : "default"
  const poolsTileDetail =
    summary.pools_total === 0 && disks.length === 0
      ? copy.noneConfiguredWord
      : summary.pools_degraded > 0
        ? `${summary.pools_degraded} ${copy.degradedWord}`
        : diskAlertsCount > 0
          ? `${summary.pools_total > 0 ? summary.pools_total : disks.length} ${copy.healthyWord} · ${formatDiskAlerts(diskAlertsCount, locale, "detail")}`
          : summary.pools_total > 0
            ? `${summary.pools_total} ${copy.healthyWord}`
            : `${disks.length} ${copy.disksCountUnit}`

  const freshBackupsTone =
    summary.backups_total > 0 && summary.backups_fresh === summary.backups_total
      ? "success"
      : "default"
  const freshBackupsDetail =
    summary.backups_total === 0
      ? copy.noneConfiguredWord
      : `${summary.backups_fresh} ${copy.freshWord}`

  const attentionBackupsTone =
    summary.backups_total === 0
      ? "default"
      : summary.backups_failed > 0
        ? "danger"
        : summary.backups_stale > 0
          ? "warning"
          : "default"
  const attentionBackupsDetail =
    summary.backups_total === 0
      ? copy.noneConfiguredWord
      : `${summary.backups_stale} ${copy.staleWord} · ${summary.backups_failed} ${copy.failedWord}`

  return (
    <div className="space-y-4">
      <PageHeader
        title={copy.title}
        meta={
          <div className="flex flex-wrap items-center gap-2 text-xs tabular-nums">
            {totalMonitored > 0 && summary.issues.length === 0 ? (
              <Status value="healthy" variant="dot" label={copy.allHealthyBadge} />
            ) : null}
            {summary.mounts_unhealthy > 0 ? (
              <Badge tone="danger" className="tabular-nums">
                {summary.mounts_unhealthy} {copy.unhealthyMountsBadge}
              </Badge>
            ) : null}
            {summary.pools_degraded > 0 ? (
              <Badge tone="danger" className="tabular-nums">
                {summary.pools_degraded} {copy.degradedPoolsBadge}
              </Badge>
            ) : null}
            {diskAlertsCount > 0 ? (
              <Badge tone={disksDanger > 0 ? "danger" : "warning"} className="tabular-nums">
                {formatDiskAlerts(diskAlertsCount, locale, "badge")}
              </Badge>
            ) : null}
            {summary.backups_stale > 0 ? (
              <Badge tone="warning" className="tabular-nums">
                {summary.backups_stale} {copy.staleBackupsBadge}
              </Badge>
            ) : null}
            {summary.backups_failed > 0 ? (
              <Badge tone="danger" className="tabular-nums">
                {summary.backups_failed} {copy.failedBackupsBadge}
              </Badge>
            ) : null}
            {snapshot?.last_checked_at ? (
              <>
                <span className="text-muted/50" aria-hidden="true">
                  ·
                </span>
                <span className="inline-flex items-center gap-1 text-muted">
                  <span>{copy.lastChecked}</span>
                  <RelativeTime value={snapshot.last_checked_at} />
                </span>
              </>
            ) : null}
          </div>
        }
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <Button
              type="button"
              variant="primary"
              size="small"
              disabled={checking || loading}
              data-testid="check-now-btn"
              onClick={() => void handleCheckNow()}
            >
              <Play className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{checking ? copy.checking : copy.checkNow}</span>
            </Button>
            <Button
              type="button"
              variant="secondary"
              size="small"
              aria-label={copy.refresh}
              title={copy.refresh}
              disabled={loading || checking}
              onClick={() => void loadSnapshot()}
              className="h-8 w-8 p-0"
            >
              <RefreshCw
                className={`h-3.5 w-3.5 ${loading || checking ? "animate-spin" : ""}`}
                aria-hidden="true"
              />
            </Button>
          </div>
        }
      />

      {notice ? (
        <div
          role="status"
          data-testid="storage-action-notice"
          className="flex items-center justify-between gap-3 rounded-lg border border-success/25 bg-success-soft px-3.5 py-2 text-xs text-success-ink"
        >
          <span>{notice}</span>
          <button type="button" onClick={() => setNotice(null)} className="font-medium hover:underline">
            {copy.close}
          </button>
        </div>
      ) : null}

      {error ? (
        <div
          role="alert"
          className="rounded-lg border border-danger/25 bg-danger-soft px-3.5 py-2.5 text-xs text-danger-ink"
        >
          {error}
        </div>
      ) : null}

      <StatGrid data-testid="storage-stat-grid">
        <StatTile
          label={copy.tileMountpoints}
          value={
            summary.mounts_total === 0
              ? "—"
              : `${summary.mounts_healthy}/${summary.mounts_total}`
          }
          tone={mountsTileTone}
          detail={mountsTileDetail}
        />
        <StatTile
          label={copy.tilePools}
          value={poolsTileValue}
          tone={poolsTileTone}
          detail={poolsTileDetail}
        />
        <StatTile
          label={copy.tileFreshBackups}
          value={
            summary.backups_total === 0
              ? "—"
              : `${summary.backups_fresh}/${summary.backups_total}`
          }
          tone={freshBackupsTone}
          detail={freshBackupsDetail}
        />
        <StatTile
          label={copy.tileAttentionBackups}
          value={
            summary.backups_total === 0
              ? "—"
              : summary.backups_stale + summary.backups_failed
          }
          tone={attentionBackupsTone}
          detail={attentionBackupsDetail}
        />
      </StatGrid>

      <div className="flex items-center gap-1 overflow-x-auto border-b border-line" role="tablist">
        {(
          [
            {
              id: "mounts",
              label: copy.tabMounts,
              count: mounts.length,
              hasAlert: summary.mounts_unhealthy > 0,
              icon: HardDrive,
            },
            {
              id: "pools",
              label: copy.tabPools,
              count: pools.length,
              hasAlert: summary.pools_degraded > 0 || diskAlertsCount > 0,
              icon: Database,
            },
            {
              id: "backups",
              label: copy.tabBackups,
              count: backups.length,
              hasAlert: summary.backups_stale > 0 || summary.backups_failed > 0,
              icon: Archive,
            },
          ] as const
        ).map(({ id, label, count, hasAlert, icon: Icon }) => (
          <button
            key={id}
            type="button"
            role="tab"
            aria-selected={activeTab === id}
            onClick={() => setTab(id)}
            className={`-mb-px inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap border-b-2 px-3 py-2 text-xs font-medium transition-colors ${
              activeTab === id
                ? "border-accent text-ink"
                : "border-transparent text-muted hover:text-ink"
            }`}
          >
            <Icon className="h-3.5 w-3.5" aria-hidden="true" />
            <span>{label}</span>
            <span className="rounded-full bg-panel-inset px-1.5 py-0.5 text-[11px] text-muted tabular-nums">
              {count}
            </span>
            {hasAlert ? <span className="h-1.5 w-1.5 rounded-full bg-danger" aria-hidden="true" /> : null}
          </button>
        ))}
      </div>

      {activeTab === "mounts" ? (
        mounts.length === 0 ? (
          <StatePanel
            kind="empty"
            title={copy.emptyMounts}
            description={copy.emptyMountsHint}
            action={
              <PluginLink pluginId="proxmox" to="" className={LINK_PILL_CLASS}>
                {copy.openProxmoxLink}
              </PluginLink>
            }
          />
        ) : (
          <DataTable
            columns={mountColumns}
            rows={mounts}
            rowKey={(r) => r.id}
            density="compact"
            searchable
            searchPlaceholder={copy.searchMounts}
            loading={loading}
            emptyTitle={copy.emptyMounts}
            onRowClick={(row) => setSelected({ kind: "mount", item: row })}
            data-testid="storage-mounts-table"
          />
        )
      ) : null}

      {activeTab === "pools" ? (
        pools.length === 0 && disks.length === 0 ? (
          <StatePanel
            kind="empty"
            title={copy.emptyPools}
            description={copy.emptyPoolsHint}
            action={
              <PluginLink pluginId="proxmox" to="" className={LINK_PILL_CLASS}>
                {copy.openProxmoxLink}
              </PluginLink>
            }
          />
        ) : (
          <div className="space-y-5">
            {pools.length > 0 ? (
              <DataTable
                columns={poolColumns}
                rows={pools}
                rowKey={(r) => r.id}
                density="compact"
                searchable
                searchPlaceholder={copy.searchPools}
                loading={loading}
                emptyTitle={copy.emptyPools}
                onRowClick={(row) => setSelected({ kind: "pool", item: row })}
                data-testid="storage-pools-table"
              />
            ) : null}

            {disks.length > 0 ? (
              <section className="space-y-2.5" data-testid="storage-disks-section">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <Cpu className="h-4 w-4 text-accent" aria-hidden="true" />
                    <h2 className="text-sm font-semibold text-ink">{copy.disksSectionTitle}</h2>
                    <Badge tone="neutral" className="tabular-nums">
                      {disks.length} {copy.disksCountUnit}
                    </Badge>
                    {diskAlertsCount > 0 ? (
                      <Badge tone={disksDanger > 0 ? "danger" : "warning"} className="tabular-nums">
                        {formatDiskAlerts(diskAlertsCount, locale, "badge")}
                      </Badge>
                    ) : null}
                  </div>
                </div>
                <DataTable
                  columns={diskColumns}
                  rows={disks}
                  rowKey={(r) => r.id}
                  density="compact"
                  searchable
                  searchPlaceholder={copy.searchDisks}
                  loading={loading}
                  onRowClick={(row) => setSelected({ kind: "disk", item: row })}
                  data-testid="storage-disks-table"
                />
              </section>
            ) : null}
          </div>
        )
      ) : null}

      {activeTab === "backups" ? (
        backups.length === 0 ? (
          <StatePanel
            kind="empty"
            title={copy.emptyBackups}
            description={copy.emptyBackupsHint}
            action={
              <div className="flex flex-wrap items-center justify-center gap-2">
                <PluginLink pluginId="proxmox" to="" className={LINK_PILL_CLASS}>
                  {copy.openProxmoxLink}
                </PluginLink>
                <PluginLink pluginId="backup_verify" to="" className={LINK_PILL_CLASS}>
                  {copy.openBackupVerifyLink}
                </PluginLink>
              </div>
            }
          />
        ) : (
          <DataTable
            columns={backupColumns}
            rows={backups}
            rowKey={(r) => r.id}
            density="compact"
            searchable
            searchPlaceholder={copy.searchBackups}
            loading={loading}
            emptyTitle={copy.emptyBackups}
            onRowClick={(row) => setSelected({ kind: "backup", item: row })}
            data-testid="storage-backups-table"
          />
        )
      ) : null}

      <Sheet
        open={selected !== null}
        onClose={() => setSelected(null)}
        title={
          selected
            ? selected.kind === "disk"
              ? `${selected.item.node} / ${selected.item.model || selected.item.devpath}`
              : selected.item.name
            : ""
        }
        meta={
          selected ? (
            <>
              {renderStatus(selected.item.status)}
              <span className="font-mono text-xs text-muted">
                {selected.kind === "mount"
                  ? copy.sheetMountTitle
                  : selected.kind === "pool"
                    ? copy.sheetPoolTitle
                    : selected.kind === "disk"
                      ? copy.sheetDiskTitle
                      : copy.sheetBackupTitle}
              </span>
            </>
          ) : null
        }
        size="lg"
        data-testid="storage-detail-sheet"
      >
        <div data-rf-plugin="storage_backup" className="space-y-3">
          {selected?.kind === "mount" ? (
            <div className="rounded-lg border border-line bg-panel px-4 py-2">
              <DetailRow label={copy.fieldTargetId} value={selected.item.id} />
              <DetailRow label={copy.fieldKind} value={selected.item.kind.toUpperCase()} />
              <DetailRow label={copy.fieldPath} value={selected.item.path} />
              <DetailRow label={copy.fieldMounted} value={selected.item.mounted ? copy.yes : copy.no} />
              <DetailRow
                label={copy.fieldSentinel}
                value={selected.item.sentinel_ok ? copy.yes : copy.no}
              />
              <DetailRow
                label={copy.fieldNonEmpty}
                value={selected.item.non_empty ? copy.nonEmptyOk : copy.emptyDir}
              />
              <DetailRow
                label={copy.fieldCapacity}
                value={
                  selected.item.total_bytes > 0
                    ? `${formatBytes(selected.item.used_bytes)} / ${formatBytes(selected.item.total_bytes)} (${selected.item.used_percent.toFixed(1)}%)`
                    : "—"
                }
              />
              <DetailRow
                label={copy.fieldCheckedAt}
                value={<RelativeTime value={selected.item.checked_at} />}
              />
              <DetailRow
                label={copy.fieldDetail}
                value={localizeStorageDetail(selected.item.detail, locale)}
              />
            </div>
          ) : null}

          {selected?.kind === "pool" ? (
            <div className="rounded-lg border border-line bg-panel px-4 py-2">
              <DetailRow label={copy.fieldTargetId} value={selected.item.id} />
              <DetailRow
                label={copy.fieldSource}
                value={<SourcePill source={selected.item.source} copy={copy} />}
              />
              {selected.item.node ? (
                <DetailRow label={copy.fieldNode} value={selected.item.node} />
              ) : null}
              <DetailRow
                label={copy.fieldBackend}
                value={copy.poolBackendLabels[selected.item.backend] ?? selected.item.backend.toUpperCase()}
              />
              <DetailRow label={copy.fieldPoolState} value={renderStatus(selected.item.state)} />
              <DetailRow label={copy.fieldScrub} value={renderStatus(selected.item.scrub_status)} />
              <DetailRow
                label={copy.fieldLastScrub}
                value={<RelativeTime value={selected.item.last_scrub_at} />}
              />
              <DetailRow label={copy.fieldErrorCount} value={String(selected.item.error_count)} />
              <DetailRow
                label={copy.fieldCapacity}
                value={
                  selected.item.total_bytes > 0
                    ? `${formatBytes(selected.item.used_bytes)} / ${formatBytes(selected.item.total_bytes)} (${selected.item.used_percent.toFixed(1)}%)`
                    : "—"
                }
              />
              <DetailRow
                label={copy.fieldCheckedAt}
                value={<RelativeTime value={selected.item.checked_at} />}
              />
              <DetailRow
                label={copy.fieldDetail}
                value={localizeStorageDetail(selected.item.detail, locale)}
              />
            </div>
          ) : null}

          {selected?.kind === "disk" ? (
            <div className="rounded-lg border border-line bg-panel px-4 py-2">
              <DetailRow label={copy.fieldTargetId} value={selected.item.id} />
              <DetailRow label={copy.fieldNode} value={selected.item.node} />
              <DetailRow label={copy.fieldDevice} value={selected.item.devpath} />
              <DetailRow label={copy.fieldModel} value={selected.item.model || "—"} />
              <DetailRow label={copy.fieldDiskType} value={selected.item.disk_type.toUpperCase()} />
              <DetailRow
                label={copy.fieldSize}
                value={selected.item.size_bytes > 0 ? formatBytes(selected.item.size_bytes) : "—"}
              />
              <DetailRow label={copy.fieldUsedFor} value={selected.item.used || "—"} />
              <DetailRow
                label={copy.fieldSmartHealth}
                value={localizeSmartHealth(selected.item.health, locale)}
              />
              <DetailRow
                label={copy.fieldWearout}
                value={selected.item.wearout !== null ? `${selected.item.wearout}%` : "—"}
              />
              <DetailRow
                label={copy.fieldTemp}
                value={selected.item.temperature_c !== null ? `${selected.item.temperature_c}°C` : "—"}
              />
              <DetailRow
                label={copy.fieldDetail}
                value={localizeStorageDetail(selected.item.detail, locale)}
              />
            </div>
          ) : null}

          {selected?.kind === "backup" ? (
            <div className="rounded-lg border border-line bg-panel px-4 py-2">
              <DetailRow label={copy.fieldTargetId} value={selected.item.id} />
              <DetailRow
                label={copy.fieldSource}
                value={<SourcePill source={selected.item.source} copy={copy} />}
              />
              {selected.item.node ? (
                <DetailRow label={copy.fieldNode} value={selected.item.node} />
              ) : null}
              <DetailRow
                label={copy.fieldKind}
                value={copy.backupKindLabels[selected.item.kind] ?? selected.item.kind}
              />
              <DetailRow
                label={copy.fieldSnapshotId}
                value={selected.item.last_snapshot_id || "—"}
              />
              <DetailRow
                label={copy.fieldLastSuccess}
                value={<RelativeTime value={selected.item.last_success_at} />}
              />
              <DetailRow
                label={copy.fieldAgeSla}
                value={`${selected.item.age_hours !== null ? `${selected.item.age_hours.toFixed(1)}h` : "—"} / ${selected.item.max_age_hours}h`}
              />
              <DetailRow
                label={copy.fieldSize}
                value={
                  selected.item.size_bytes !== null ? formatBytes(selected.item.size_bytes) : "—"
                }
              />
              <DetailRow
                label={copy.fieldCheckedAt}
                value={<RelativeTime value={selected.item.checked_at} />}
              />
              <DetailRow
                label={copy.fieldDetail}
                value={localizeStorageDetail(selected.item.detail, locale)}
              />
            </div>
          ) : null}
        </div>
      </Sheet>
    </div>
  )
}
