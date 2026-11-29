import {
  Badge,
  DataTable,
  RelativeTime,
  StatGrid,
  StatTile,
  Status,
  type DataTableColumn,
  type SdkLocale,
} from "@reliaforge/plugin-sdk"
import { AlertTriangle, Database, HardDrive, ShieldCheck } from "lucide-react"
import { useMemo } from "react"
import { formatBytes, formatDurationSeconds } from "./format"
import {
  formatDiskUsage,
  formatSmartHealth,
  formatTaskExitStatus,
  type getProxmoxCopy,
} from "./i18n"
import type {
  ProxmoxBackupJobItem,
  ProxmoxBackupsResponse,
  ProxmoxDiskItem,
  ProxmoxDisksResponse,
} from "./types"

type Copy = ReturnType<typeof getProxmoxCopy>

function barTone(fraction: number): string {
  if (fraction >= 0.9) return "bg-danger"
  if (fraction >= 0.8) return "bg-warning"
  return "bg-accent"
}

function smartHealthStatusValue(health: string): string {
  const upper = health.trim().toUpperCase()
  if (upper === "PASSED" || upper === "OK") return "ok"
  if (upper === "UNKNOWN") return "unknown"
  return "error"
}

export function TaskStatusBadge({
  status,
  ok,
  running,
  locale,
}: {
  status: string
  ok: boolean
  running: boolean
  locale: SdkLocale
}) {
  const statusLabel =
    status.trim().toUpperCase() === "OK"
      ? formatTaskExitStatus(status, locale)
      : status || "—"
  return (
    <div className="max-w-[16rem] truncate" title={status || undefined}>
      <Status
        value={ok ? "ok" : running ? "running" : "error"}
        label={statusLabel}
        className="max-w-full overflow-hidden [&>span:last-child]:min-w-0 [&>span:last-child]:truncate"
      />
    </div>
  )
}

export function BackupsTabPanel({
  backups,
  loading,
  error,
  locale,
  copy,
  onInspectJob,
}: {
  backups: ProxmoxBackupsResponse | null
  loading: boolean
  error?: string
  locale: SdkLocale
  copy: Copy
  onInspectJob: (job: ProxmoxBackupJobItem) => void
}) {
  const jobs = backups?.jobs ?? []
  const showStorageCol = useMemo(() => jobs.some((job) => Boolean(job.storage)), [jobs])
  const showSizeCol = useMemo(() => jobs.some((job) => job.size_bytes !== null), [jobs])

  const columns = useMemo<DataTableColumn<ProxmoxBackupJobItem>[]>(() => {
    const baseCols: DataTableColumn<ProxmoxBackupJobItem>[] = [
      {
        id: "vmid",
        header: copy.colGuestId,
        accessor: (row) =>
          `${row.vmid ?? copy.backupsMultiVm} ${row.guest_name ?? ""}`.trim(),
        nowrap: true,
        cell: (row) => {
          if (!row.vmid) {
            return <span className="text-xs font-medium text-muted">{copy.backupsMultiVm}</span>
          }
          return (
            <span className="inline-flex items-center gap-1 text-xs text-ink">
              <span className="font-mono font-semibold tabular-nums">{row.vmid}</span>
              {row.guest_name ? (
                <span className="text-muted">· {row.guest_name}</span>
              ) : null}
            </span>
          )
        },
      },
    ]

    if (showStorageCol) {
      baseCols.push({
        id: "storage",
        header: copy.colBackupStorage,
        accessor: (row) => row.storage ?? "",
        nowrap: true,
        cell: (row) => <span className="font-mono text-xs text-muted">{row.storage || "—"}</span>,
      })
    }

    baseCols.push(
      {
        id: "state",
        header: copy.colTaskState,
        accessor: (row) => row.state,
        nowrap: true,
        cell: (row) => <Status value={row.state} />,
      },
      {
        id: "status",
        header: copy.colTaskStatus,
        accessor: (row) => row.status,
        nowrap: true,
        cell: (row) => (
          <TaskStatusBadge
            status={row.status}
            ok={row.ok}
            running={row.state === "running"}
            locale={locale}
          />
        ),
      },
      {
        id: "starttime",
        header: copy.colTaskTime,
        accessor: (row) => row.starttime,
        numeric: true,
        nowrap: true,
        cell: (row) => (
          <RelativeTime
            value={row.starttime ? row.starttime * 1000 : null}
            className="text-xs text-muted"
          />
        ),
      },
      {
        id: "duration",
        header: copy.colBackupDuration,
        accessor: (row) => row.duration_seconds ?? -1,
        numeric: true,
        align: "right",
        nowrap: true,
        cell: (row) => (
          <span className="font-mono text-xs tabular-nums text-muted">
            {formatDurationSeconds(row.duration_seconds, locale)}
          </span>
        ),
      },
    )

    if (showSizeCol) {
      baseCols.push({
        id: "size",
        header: copy.colBackupSize,
        accessor: (row) => row.size_bytes ?? -1,
        numeric: true,
        align: "right",
        nowrap: true,
        hideBelow: "md",
        cell: (row) => (
          <span className="font-mono text-xs tabular-nums text-muted">
            {row.size_bytes !== null ? formatBytes(row.size_bytes) : "—"}
          </span>
        ),
      })
    }

    baseCols.push({
      id: "upid",
      header: copy.colUpid,
      accessor: (row) => row.upid,
      truncate: true,
      width: 220,
      hideBelow: "lg",
      cell: (row) => <span className="font-mono text-[11px] text-muted">{row.upid}</span>,
    })

    return baseCols
  }, [copy, locale, showSizeCol, showStorageCol])

  return (
    <div className="space-y-3" data-testid="proxmox-backups-panel">
      {error ? (
        <p role="alert" className="rounded-md bg-danger-soft px-3 py-2 text-xs text-danger-ink">
          {error}
        </p>
      ) : null}

      {backups ? (
        <StatGrid className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <StatTile
            className="min-w-0"
            label={copy.backupsLastSuccess}
            value={
              backups.last_success_timestamp ? (
                <RelativeTime value={backups.last_success_timestamp * 1000} />
              ) : (
                copy.backupsNeverSucceeded
              )
            }
            meta={`${copy.backupsThreshold}: ${backups.stale_threshold_hours}h`}
            tone={backups.stale ? "warning" : "success"}
            detail={
              <Badge tone={backups.stale ? "warning" : "success"}>
                {backups.stale ? copy.backupsStale : copy.backupsHealthy}
              </Badge>
            }
          />
          <StatTile
            className="min-w-0"
            label={copy.backupsTotalRecent}
            value={String(backups.total_recent)}
          />
          <StatTile
            className="min-w-0"
            label={copy.backupsFailedRecent}
            value={String(backups.failed_recent)}
            tone={backups.failed_recent > 0 ? "danger" : "default"}
          />
        </StatGrid>
      ) : null}

      <DataTable
        columns={columns}
        rows={jobs}
        rowKey={(row) => row.upid}
        density="compact"
        searchable
        loading={loading}
        emptyTitle={copy.backupsEmpty}
        onRowClick={onInspectJob}
        data-testid="proxmox-backups-table"
      />
    </div>
  )
}

export function DisksTabPanel({
  disks,
  loading,
  error,
  locale,
  copy,
}: {
  disks: ProxmoxDisksResponse | null
  loading: boolean
  error?: string
  locale: SdkLocale
  copy: Copy
}) {
  const diskColumns = useMemo<DataTableColumn<ProxmoxDiskItem>[]>(
    () => [
      {
        id: "devpath",
        header: copy.colDiskDevice,
        accessor: (row) => row.devpath,
        nowrap: true,
        cell: (row) => <span className="font-mono text-xs font-semibold text-ink">{row.devpath}</span>,
      },
      {
        id: "model",
        header: copy.colDiskModel,
        accessor: (row) => `${row.model} ${row.serial}`,
        minWidth: 160,
        truncate: true,
        cell: (row) => (
          <div className="min-w-0">
            <div className="truncate text-xs font-medium text-ink">{row.model || "—"}</div>
            {row.serial ? (
              <div className="truncate font-mono text-[11px] text-muted">{row.serial}</div>
            ) : null}
          </div>
        ),
      },
      {
        id: "disk_type",
        header: copy.colDiskType,
        accessor: (row) => row.disk_type,
        nowrap: true,
        cell: (row) => <Badge tone="neutral">{row.disk_type.toUpperCase()}</Badge>,
      },
      {
        id: "size_bytes",
        header: copy.colDiskSize,
        accessor: (row) => row.size_bytes,
        numeric: true,
        align: "right",
        nowrap: true,
        cell: (row) => (
          <span className="font-mono text-xs tabular-nums text-ink">
            {formatBytes(row.size_bytes)}
          </span>
        ),
      },
      {
        id: "health",
        header: copy.colSmartHealth,
        accessor: (row) => `${row.health} ${formatSmartHealth(row.health, locale)}`,
        nowrap: true,
        cell: (row) => (
          <Status
            value={smartHealthStatusValue(row.health)}
            label={formatSmartHealth(row.health, locale)}
          />
        ),
      },
      {
        id: "wearout",
        header: copy.colDiskWearout,
        accessor: (row) => row.wearout ?? -1,
        numeric: true,
        align: "right",
        nowrap: true,
        cell: (row) => {
          const wearTone =
            row.wearout !== null && row.wearout <= 15
              ? "font-semibold text-danger-ink"
              : row.wearout !== null && row.wearout <= 35
                ? "font-semibold text-warning-ink"
                : "text-ink"
          return (
            <span className={`font-mono text-xs tabular-nums ${wearTone}`}>
              {row.wearout !== null ? `${row.wearout}%` : "—"}
            </span>
          )
        },
      },
      {
        id: "temperature_c",
        header: copy.colDiskTemp,
        accessor: (row) => row.temperature_c ?? -1,
        numeric: true,
        align: "right",
        nowrap: true,
        cell: (row) => (
          <span
            className={`font-mono text-xs tabular-nums ${
              row.temperature_c !== null && row.temperature_c >= 65
                ? "font-semibold text-warning-ink"
                : "text-muted"
            }`}
          >
            {row.temperature_c !== null ? `${row.temperature_c} °C` : "—"}
          </span>
        ),
      },
      {
        id: "used",
        header: copy.colDiskUsed,
        accessor: (row) => `${row.used} ${formatDiskUsage(row.used, locale)}`,
        nowrap: true,
        hideBelow: "md",
        cell: (row) => (
          <span className="text-xs text-muted">{formatDiskUsage(row.used, locale)}</span>
        ),
      },
    ],
    [copy, locale],
  )

  const zfsPools = disks?.zfs_pools ?? []

  return (
    <div className="space-y-4" data-testid="proxmox-disks-panel">
      {error ? (
        <p role="alert" className="rounded-md bg-danger-soft px-3 py-2 text-xs text-danger-ink">
          {error}
        </p>
      ) : null}

      <section className="space-y-2">
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-1.5">
            <HardDrive className="h-3.5 w-3.5 text-muted" aria-hidden="true" />
            <h3 className="text-xs font-semibold text-muted">{copy.disksHeading}</h3>
          </div>
          {disks?.has_warnings ? (
            <Badge tone="warning">
              <span className="inline-flex items-center gap-1">
                <AlertTriangle className="h-3 w-3" aria-hidden="true" />
                {copy.disksWarningBadge}
              </span>
            </Badge>
          ) : disks && disks.disks.length > 0 ? (
            <Badge tone="success">
              <span className="inline-flex items-center gap-1">
                <ShieldCheck className="h-3 w-3" aria-hidden="true" />
                {copy.disksHealthyBadge}
              </span>
            </Badge>
          ) : null}
        </div>
        <DataTable
          columns={diskColumns}
          rows={disks?.disks ?? []}
          rowKey={(row) => row.devpath}
          density="compact"
          searchable
          loading={loading}
          emptyTitle={copy.disksEmpty}
          data-testid="proxmox-disks-table"
        />
      </section>

      {zfsPools.length > 0 ? (
        <section className="space-y-2" data-testid="proxmox-zfs-pools">
          <div className="flex items-center gap-1.5">
            <Database className="h-3.5 w-3.5 text-muted" aria-hidden="true" />
            <h3 className="text-xs font-semibold text-muted">{copy.zfsHeading}</h3>
          </div>
          <div className="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-[repeat(auto-fit,minmax(220px,1fr))]">
            {zfsPools.map((pool) => {
              const fraction = pool.size_bytes > 0 ? pool.alloc_bytes / pool.size_bytes : 0
              const pct = Math.min(100, Math.max(0, fraction * 100))
              return (
                <div
                  key={pool.name}
                  className="space-y-1.5 rounded-lg border border-line bg-panel px-3.5 py-2.5 shadow-panel"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="truncate font-mono text-xs font-semibold text-ink">
                      {pool.name}
                    </span>
                    <Status
                      value={pool.degraded ? "error" : "online"}
                      label={pool.health}
                    />
                  </div>
                  <div className="h-1.5 w-full overflow-hidden rounded-sm bg-neutral-soft">
                    <div
                      className={`h-full transition-all ${barTone(fraction)}`}
                      style={{ width: `${pct.toFixed(1)}%` }}
                    />
                  </div>
                  <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] tabular-nums text-muted">
                    <span>
                      {formatBytes(pool.alloc_bytes)} / {formatBytes(pool.size_bytes)} ({pct.toFixed(0)}%)
                    </span>
                    <span>
                      {copy.zfsFree} {formatBytes(pool.free_bytes)}
                      {pool.frag_percent !== null ? ` · ${copy.zfsFrag} ${pool.frag_percent}%` : ""}
                    </span>
                  </div>
                </div>
              )
            })}
          </div>
        </section>
      ) : null}
    </div>
  )
}
