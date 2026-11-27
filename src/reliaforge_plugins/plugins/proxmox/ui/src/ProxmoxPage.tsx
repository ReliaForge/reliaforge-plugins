import {
  Badge,
  Button,
  ConfirmActionDialog,
  DataTable,
  LogViewer,
  PageHeader,
  RelativeTime,
  RowActions,
  Sheet,
  Sparkline,
  StatGrid,
  StatTile,
  StatePanel,
  Status,
  TerminalPane,
  apiFetch,
  createWebSocketUrl,
  useLocale,
  type ConfirmActionRequest,
  type DataTableColumn,
  type LogLine,
  type PluginPageProps,
  type RowActionMenuEntry,
} from "@reliaforge/plugin-sdk"
import {
  Activity,
  ExternalLink,
  HardDrive,
  ListChecks,
  RefreshCw,
  ScrollText,
  Server,
  Terminal,
} from "lucide-react"
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { formatBytes, formatRate, formatUptime } from "./format"
import { getProxmoxCopy } from "./i18n"
import type {
  ActionExecuteResponse,
  ActionPreviewResponse,
  GuestAction,
  GuestKind,
  ProxmoxGuest,
  ProxmoxGuestsResponse,
  ProxmoxOverviewResponse,
  ProxmoxRrdPoint,
  ProxmoxRrdResponse,
  ProxmoxStorageResponse,
  ProxmoxSyslogResponse,
  ProxmoxTask,
  ProxmoxTaskLogResponse,
  ProxmoxTasksResponse,
  RrdTimeframe,
} from "./types"

type ProxmoxTab = "guests" | "tasks" | "syslog"
type GuestSheetTab = "overview" | "terminal"

interface PendingGuestAction {
  guest: ProxmoxGuest
  action: GuestAction
  preview: ActionPreviewResponse
}

interface GuestSheetState {
  guest: ProxmoxGuest
  tab: GuestSheetTab
}

function formatGuestDisk(guest: ProxmoxGuest): string {
  if (guest.kind === "qemu" && guest.disk_used_bytes === 0) {
    return guest.disk_total_bytes > 0 ? formatBytes(guest.disk_total_bytes) : "—"
  }
  return `${formatBytes(guest.disk_used_bytes)} / ${formatBytes(guest.disk_total_bytes)}`
}

function storageBarTone(fraction: number): string {
  if (fraction >= 0.9) return "bg-danger"
  if (fraction >= 0.8) return "bg-warning"
  return "bg-accent"
}

function metricTone(ratio: number): "default" | "warning" | "danger" {
  if (ratio >= 0.9) return "danger"
  if (ratio >= 0.8) return "warning"
  return "default"
}

function TimeframePills({
  value,
  onChange,
  copy,
}: {
  value: RrdTimeframe
  onChange: (next: RrdTimeframe) => void
  copy: ReturnType<typeof getProxmoxCopy>
}) {
  return (
    <div className="inline-flex rounded-md border border-line bg-panel p-0.5">
      {(
        [
          { id: "hour", label: copy.timeframeHour },
          { id: "day", label: copy.timeframeDay },
          { id: "week", label: copy.timeframeWeek },
        ] as const
      ).map((tf) => (
        <button
          key={tf.id}
          type="button"
          onClick={() => onChange(tf.id)}
          className={`rounded px-2 py-0.5 text-xs font-medium transition-colors ${
            value === tf.id ? "bg-accent-soft text-accent" : "text-muted hover:text-ink"
          }`}
        >
          {tf.label}
        </button>
      ))}
    </div>
  )
}

function RrdStatTiles({
  cpuPct,
  cpuMeta,
  cpuRatio,
  memUsedBytes,
  memTotalBytes,
  points,
  copy,
  testId,
}: {
  cpuPct: number
  cpuMeta?: string
  cpuRatio: number
  memUsedBytes: number
  memTotalBytes: number
  points: ProxmoxRrdPoint[]
  copy: ReturnType<typeof getProxmoxCopy>
  testId?: string
}) {
  const memRatio = memTotalBytes > 0 ? memUsedBytes / memTotalBytes : 0
  const latestPoint = points.length > 0 ? points[points.length - 1] : null

  return (
    <StatGrid data-testid={testId}>
      <StatTile
        label={copy.rrdCpu}
        meta={cpuMeta}
        value={`${cpuPct.toFixed(1)}%`}
        tone={metricTone(cpuRatio)}
        chart={
          <Sparkline
            values={points.map((p) => p.cpu_ratio * 100)}
            min={0}
            max={100}
            color={cpuRatio >= 0.8 ? "warning" : "accent"}
            label={copy.rrdCpu}
          />
        }
      />
      <StatTile
        label={copy.rrdMem}
        meta={`/ ${formatBytes(memTotalBytes)} (${(memRatio * 100).toFixed(0)}%)`}
        value={formatBytes(memUsedBytes)}
        tone={metricTone(memRatio)}
        chart={
          <Sparkline
            values={points.map((p) => p.mem_used_bytes / 1024 ** 3)}
            color={metricTone(memRatio) === "default" ? "accent" : metricTone(memRatio)}
            label={copy.rrdMem}
          />
        }
      />
      <StatTile
        label={copy.rrdNetIn}
        value={latestPoint ? formatRate(latestPoint.netin_bps) : "—"}
        chart={
          <Sparkline
            values={points.map((p) => p.netin_bps / 1024)}
            color="info"
            label={copy.rrdNetIn}
          />
        }
      />
      <StatTile
        label={copy.rrdNetOut}
        value={latestPoint ? formatRate(latestPoint.netout_bps) : "—"}
        chart={
          <Sparkline
            values={points.map((p) => p.netout_bps / 1024)}
            color="accent"
            label={copy.rrdNetOut}
          />
        }
      />
    </StatGrid>
  )
}

export function ProxmoxPage(_props: PluginPageProps) {
  const { locale } = useLocale()
  const copy = getProxmoxCopy(locale)

  const [overview, setOverview] = useState<ProxmoxOverviewResponse | null>(null)
  const [selectedNode, setSelectedNode] = useState("")
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  const [tab, setTab] = useState<ProxmoxTab>("guests")
  const [kindFilter, setKindFilter] = useState<"all" | GuestKind>("all")
  const [timeframe, setTimeframe] = useState<RrdTimeframe>("hour")

  const [guests, setGuests] = useState<ProxmoxGuest[]>([])
  const [storages, setStorages] = useState<ProxmoxStorageResponse | null>(null)
  const [nodeRrd, setNodeRrd] = useState<ProxmoxRrdResponse | null>(null)
  const [tasks, setTasks] = useState<ProxmoxTask[]>([])
  const [syslog, setSyslog] = useState<ProxmoxSyslogResponse | null>(null)
  const [nodeLoading, setNodeLoading] = useState(false)
  const [nodeErrors, setNodeErrors] = useState<
    Partial<Record<"guests" | "storage" | "rrd" | "tasks" | "syslog", string>>
  >({})

  const [selectedTask, setSelectedTask] = useState<ProxmoxTask | null>(null)
  const [taskLog, setTaskLog] = useState<ProxmoxTaskLogResponse | null>(null)
  const [taskLogLoading, setTaskLogLoading] = useState(false)
  const [taskLogError, setTaskLogError] = useState<string | null>(null)

  const [guestSheet, setGuestSheet] = useState<GuestSheetState | null>(null)
  const [guestRrd, setGuestRrd] = useState<ProxmoxRrdResponse | null>(null)
  const [guestRrdError, setGuestRrdError] = useState<string | null>(null)

  const [pendingAction, setPendingAction] = useState<PendingGuestAction | null>(null)
  const [actionExecuting, setActionExecuting] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)

  const nodeRequestIdRef = useRef(0)
  const taskLogRequestIdRef = useRef(0)
  const guestRrdRequestIdRef = useRef(0)

  const loadOverview = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const payload = await apiFetch<ProxmoxOverviewResponse>("/plugins/proxmox/overview")
      setOverview(payload)
      setSelectedNode((prev) => {
        if (prev && payload.nodes.some((n) => n.node === prev)) return prev
        return payload.nodes[0]?.node ?? ""
      })
    } catch (err) {
      setError(err instanceof Error ? err.message : copy.errorFallback)
    } finally {
      setLoading(false)
    }
  }, [copy.errorFallback])

  const loadNodeDetails = useCallback(
    async (node: string, tf: RrdTimeframe) => {
      if (!node) return
      const reqId = ++nodeRequestIdRef.current
      setNodeLoading(true)
      setNodeErrors({})
      const enc = encodeURIComponent(node)
      const [guestsRes, storageRes, rrdRes, tasksRes, syslogRes] = await Promise.allSettled([
        apiFetch<ProxmoxGuestsResponse>(`/plugins/proxmox/nodes/${enc}/guests`),
        apiFetch<ProxmoxStorageResponse>(`/plugins/proxmox/nodes/${enc}/storage`),
        apiFetch<ProxmoxRrdResponse>(`/plugins/proxmox/nodes/${enc}/rrd?timeframe=${tf}`),
        apiFetch<ProxmoxTasksResponse>(`/plugins/proxmox/nodes/${enc}/tasks?limit=50`),
        apiFetch<ProxmoxSyslogResponse>(`/plugins/proxmox/nodes/${enc}/syslog?limit=200`),
      ])
      if (reqId !== nodeRequestIdRef.current) return

      const nextErrors: Partial<Record<"guests" | "storage" | "rrd" | "tasks" | "syslog", string>> = {}
      if (guestsRes.status === "fulfilled") {
        setGuests(guestsRes.value.guests)
      } else {
        setGuests([])
        nextErrors.guests = guestsRes.reason instanceof Error ? guestsRes.reason.message : copy.errorFallback
      }
      if (storageRes.status === "fulfilled") {
        setStorages(storageRes.value)
      } else {
        setStorages(null)
        nextErrors.storage = storageRes.reason instanceof Error ? storageRes.reason.message : copy.errorFallback
      }
      if (rrdRes.status === "fulfilled") {
        setNodeRrd(rrdRes.value)
      } else {
        setNodeRrd(null)
        nextErrors.rrd = rrdRes.reason instanceof Error ? rrdRes.reason.message : copy.errorFallback
      }
      if (tasksRes.status === "fulfilled") {
        setTasks(tasksRes.value.tasks)
      } else {
        setTasks([])
        nextErrors.tasks = tasksRes.reason instanceof Error ? tasksRes.reason.message : copy.errorFallback
      }
      if (syslogRes.status === "fulfilled") {
        setSyslog(syslogRes.value)
      } else {
        setSyslog(null)
        nextErrors.syslog = syslogRes.reason instanceof Error ? syslogRes.reason.message : copy.errorFallback
      }

      setNodeErrors(nextErrors)
      setNodeLoading(false)
    },
    [copy.errorFallback],
  )

  useEffect(() => {
    void loadOverview()
  }, [loadOverview])

  useEffect(() => {
    // Reset node-scoped drawers/sheets when switching nodes.
    setGuestSheet(null)
    setGuestRrd(null)
    setGuestRrdError(null)
    setSelectedTask(null)
    setTaskLog(null)
    setTaskLogError(null)
  }, [selectedNode])

  useEffect(() => {
    if (overview?.configured && selectedNode) {
      void loadNodeDetails(selectedNode, timeframe)
    }
  }, [loadNodeDetails, overview?.configured, selectedNode, timeframe])

  const loadGuestRrd = useCallback(
    async (guest: ProxmoxGuest, tf: RrdTimeframe) => {
      if (!selectedNode) return
      const reqId = ++guestRrdRequestIdRef.current
      setGuestRrd(null)
      setGuestRrdError(null)
      try {
        const data = await apiFetch<ProxmoxRrdResponse>(
          `/plugins/proxmox/nodes/${encodeURIComponent(selectedNode)}/${guest.kind}/${guest.vmid}/rrd?timeframe=${tf}`,
        )
        if (reqId !== guestRrdRequestIdRef.current) return
        setGuestRrd(data)
      } catch (err) {
        if (reqId !== guestRrdRequestIdRef.current) return
        setGuestRrdError(err instanceof Error ? err.message : copy.errorFallback)
      }
    },
    [copy.errorFallback, selectedNode],
  )

  const openGuestSheet = useCallback(
    (guest: ProxmoxGuest, sheetTab: GuestSheetTab) => {
      const canTerminal = guest.kind === "lxc" && guest.terminal_available && Boolean(selectedNode)
      const resolvedTab: GuestSheetTab = sheetTab === "terminal" && !canTerminal ? "overview" : sheetTab
      setGuestSheet({ guest, tab: resolvedTab })
      void loadGuestRrd(guest, timeframe)
    },
    [loadGuestRrd, selectedNode, timeframe],
  )

  const inspectTask = useCallback(
    async (task: ProxmoxTask) => {
      if (!selectedNode) return
      const reqId = ++taskLogRequestIdRef.current
      setSelectedTask(task)
      setTaskLog(null)
      setTaskLogError(null)
      setTaskLogLoading(true)
      try {
        const log = await apiFetch<ProxmoxTaskLogResponse>(
          `/plugins/proxmox/nodes/${encodeURIComponent(selectedNode)}/tasks/${encodeURIComponent(task.upid)}/log`,
        )
        if (reqId !== taskLogRequestIdRef.current || log.upid !== task.upid) return
        setTaskLog(log)
      } catch (err) {
        if (reqId !== taskLogRequestIdRef.current) return
        setTaskLogError(err instanceof Error ? err.message : copy.errorFallback)
      } finally {
        if (reqId === taskLogRequestIdRef.current) {
          setTaskLogLoading(false)
        }
      }
    },
    [copy.errorFallback, selectedNode],
  )

  const previewGuestAction = useCallback(
    async (guest: ProxmoxGuest, action: GuestAction) => {
      if (!selectedNode) return
      setActionError(null)
      setError(null)
      try {
        const preview = await apiFetch<ActionPreviewResponse>(
          `/plugins/proxmox/nodes/${encodeURIComponent(selectedNode)}/${guest.kind}/${guest.vmid}/actions/preview`,
          { method: "POST", body: { action } },
        )
        setPendingAction({ guest, action, preview })
      } catch (err) {
        setError(err instanceof Error ? err.message : copy.errorFallback)
      }
    },
    [copy.errorFallback, selectedNode],
  )

  const confirmGuestAction = useCallback(async () => {
    if (!pendingAction || !selectedNode) return
    setActionExecuting(true)
    setActionError(null)
    try {
      const result = await apiFetch<ActionExecuteResponse>(
        `/plugins/proxmox/nodes/${encodeURIComponent(selectedNode)}/${pendingAction.guest.kind}/${pendingAction.guest.vmid}/actions/execute`,
        { method: "POST", body: { token: pendingAction.preview.token } },
      )
      if (result.status !== "succeeded") {
        setPendingAction(null)
        setActionError(null)
        setError(`${result.message || result.status} (${copy.auditRecorded}: ${result.audit_id})`)
        return
      }
      setPendingAction(null)
      setNotice(`${result.message} (${copy.auditRecorded}: ${result.audit_id})`)
      await Promise.all([loadOverview(), loadNodeDetails(selectedNode, timeframe)])
    } catch (err) {
      setPendingAction(null)
      setActionError(null)
      setError(err instanceof Error ? err.message : copy.errorFallback)
    } finally {
      setActionExecuting(false)
    }
  }, [copy.auditRecorded, copy.errorFallback, loadNodeDetails, loadOverview, pendingAction, selectedNode, timeframe])

  const activeGuest = guestSheet?.guest ?? null
  const terminalConnection = useMemo(() => {
    if (!activeGuest || activeGuest.kind !== "lxc" || !activeGuest.terminal_available || !selectedNode) {
      return null
    }
    return {
      wsUrl: createWebSocketUrl(
        `/plugins/proxmox/ws/nodes/${encodeURIComponent(selectedNode)}/lxc/${activeGuest.vmid}/terminal`,
      ),
    }
  }, [activeGuest?.kind, activeGuest?.terminal_available, activeGuest?.vmid, selectedNode])

  const filteredGuests = useMemo(() => {
    if (kindFilter === "all") return guests
    return guests.filter((g) => g.kind === kindFilter)
  }, [guests, kindFilter])

  const actionButtonLabel = useCallback(
    (act: string) => {
      if (act === "start") return copy.actionStart
      if (act === "shutdown") return copy.actionShutdown
      if (act === "reboot") return copy.actionReboot
      if (act === "stop") return copy.actionStop
      return act
    },
    [copy.actionReboot, copy.actionShutdown, copy.actionStart, copy.actionStop],
  )

  const guestColumns = useMemo<DataTableColumn<ProxmoxGuest>[]>(
    () => [
      {
        id: "vmid",
        header: copy.colGuestId,
        accessor: (row) => row.vmid,
        sortValue: (row) => row.vmid,
        width: 112,
        nowrap: true,
        numeric: true,
        cell: (row) => (
          <span className="inline-flex items-center gap-1.5">
            <Badge tone="neutral">{row.kind.toUpperCase()}</Badge>
            <span className="font-mono text-xs font-semibold tabular-nums text-ink">{row.vmid}</span>
          </span>
        ),
      },
      {
        id: "name",
        header: copy.colName,
        accessor: (row) => `${row.name} ${row.tags.join(" ")}`,
        minWidth: 160,
        truncate: true,
        cell: (row) => (
          <span className="inline-flex items-center gap-1.5">
            <span className="font-medium text-ink">{row.name}</span>
            {row.tags.map((tag) => (
              <Badge key={tag} tone="neutral">
                {tag}
              </Badge>
            ))}
          </span>
        ),
      },
      {
        id: "status",
        header: copy.colStatus,
        accessor: (row) => row.status,
        nowrap: true,
        cell: (row) => <Status value={row.status} />,
      },
      {
        id: "cpu",
        header: copy.colCpu,
        accessor: (row) => row.cpu_ratio,
        numeric: true,
        align: "right",
        nowrap: true,
        cell: (row) => (
          <span className="font-mono text-xs tabular-nums text-ink">
            {(row.cpu_ratio * 100).toFixed(1)}% · {row.cpus}c
          </span>
        ),
      },
      {
        id: "ram",
        header: copy.colRam,
        accessor: (row) => row.mem_used_bytes,
        numeric: true,
        align: "right",
        nowrap: true,
        cell: (row) => (
          <span className="font-mono text-xs tabular-nums text-ink">
            {formatBytes(row.mem_used_bytes)} / {formatBytes(row.mem_total_bytes)}
          </span>
        ),
      },
      {
        id: "disk",
        header: copy.colDisk,
        accessor: (row) => row.disk_total_bytes,
        numeric: true,
        align: "right",
        nowrap: true,
        hideBelow: "md",
        cell: (row) => (
          <span className="font-mono text-xs tabular-nums text-muted">{formatGuestDisk(row)}</span>
        ),
      },
      {
        id: "uptime",
        header: copy.colUptime,
        accessor: (row) => row.uptime_seconds,
        numeric: true,
        align: "right",
        nowrap: true,
        hideBelow: "lg",
        cell: (row) => (
          <span className="text-xs tabular-nums text-muted">
            {formatUptime(row.uptime_seconds, locale)}
          </span>
        ),
      },
      {
        id: "actions",
        header: copy.colActions,
        align: "right",
        sticky: "right",
        nowrap: true,
        cell: (row) => {
          const canTerminal = row.kind === "lxc" && row.terminal_available && Boolean(selectedNode)
          const inline = [
            canTerminal
              ? {
                  id: "terminal",
                  label: copy.openTerminal,
                  icon: <Terminal className="h-3.5 w-3.5" aria-hidden="true" />,
                  onClick: () => openGuestSheet(row, "terminal"),
                }
              : {
                  id: "metrics",
                  label: copy.inspectRrd,
                  icon: <Activity className="h-3.5 w-3.5" aria-hidden="true" />,
                  onClick: () => openGuestSheet(row, "overview"),
                },
            ...(row.console_url
              ? [
                  {
                    id: "novnc",
                    label: copy.openNoVnc,
                    icon: <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />,
                    onClick: () => {
                      window.open(row.console_url, "_blank", "noopener,noreferrer")
                    },
                  },
                ]
              : []),
          ]

          const regularActions = row.allowed_actions.filter((act) => act !== "stop")
          const hasStop = row.allowed_actions.includes("stop")
          const menu: RowActionMenuEntry[] = [
            {
              id: "metrics",
              label: copy.inspectRrd,
              icon: <Activity className="h-3.5 w-3.5" aria-hidden="true" />,
              onClick: () => openGuestSheet(row, "overview"),
            },
            ...(canTerminal
              ? [
                  {
                    id: "terminal",
                    label: copy.openTerminal,
                    icon: <Terminal className="h-3.5 w-3.5" aria-hidden="true" />,
                    onClick: () => openGuestSheet(row, "terminal"),
                  },
                ]
              : []),
            ...regularActions.map((act) => ({
              id: act,
              label: actionButtonLabel(act),
              onClick: () => void previewGuestAction(row, act as GuestAction),
            })),
            ...(hasStop
              ? [
                  "separator" as const,
                  {
                    id: "stop",
                    label: copy.actionStop,
                    tone: "danger" as const,
                    onClick: () => void previewGuestAction(row, "stop"),
                  },
                ]
              : []),
          ]

          return <RowActions inline={inline} menu={menu} />
        },
      },
    ],
    [actionButtonLabel, copy, locale, openGuestSheet, previewGuestAction, selectedNode],
  )

  const taskColumns = useMemo<DataTableColumn<ProxmoxTask>[]>(
    () => [
      {
        id: "type",
        header: copy.colTaskType,
        accessor: (row) => row.type,
        nowrap: true,
        cell: (row) => <span className="font-mono text-xs font-semibold text-ink">{row.type}</span>,
      },
      {
        id: "vmid",
        header: copy.colGuestId,
        accessor: (row) => row.vmid ?? "",
        numeric: true,
        nowrap: true,
        cell: (row) => <span className="font-mono text-xs tabular-nums text-muted">{row.vmid || "—"}</span>,
      },
      {
        id: "user",
        header: copy.colTaskUser,
        accessor: (row) => row.user,
        nowrap: true,
        hideBelow: "md",
        cell: (row) => <span className="text-xs text-ink">{row.user}</span>,
      },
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
          <Status
            value={row.status === "OK" ? "ok" : row.status ? "error" : "unknown"}
            label={row.status || "—"}
          />
        ),
      },
      {
        id: "starttime",
        header: copy.colTaskTime,
        accessor: (row) => row.starttime,
        numeric: true,
        nowrap: true,
        cell: (row) => <RelativeTime value={row.starttime ? row.starttime * 1000 : null} className="text-xs text-muted" />,
      },
      {
        id: "upid",
        header: copy.colUpid,
        accessor: (row) => row.upid,
        truncate: true,
        width: 240,
        hideBelow: "lg",
        cell: (row) => <span className="font-mono text-[11px] text-muted">{row.upid}</span>,
      },
    ],
    [copy],
  )

  const syslogLines = useMemo<LogLine[]>(() => {
    return (syslog?.lines ?? []).map((line) => ({
      id: `sys-${line.n}`,
      message: line.t,
    }))
  }, [syslog])

  const taskLogLines = useMemo<LogLine[]>(() => {
    return (taskLog?.lines ?? []).map((line) => ({
      id: `task-${line.n}`,
      message: line.t,
    }))
  }, [taskLog])

  if (loading && !overview) {
    return <StatePanel kind="loading" title={copy.loadingTitle} />
  }

  if (error && !overview) {
    return <StatePanel kind="error" title={copy.errorTitle} description={error} onRetry={loadOverview} />
  }

  if (overview && !overview.configured) {
    return <StatePanel kind="empty" title={copy.unconfiguredTitle} description={copy.unconfiguredDescription} />
  }

  const activeNode = overview?.nodes.find((n) => n.node === selectedNode) ?? overview?.nodes[0] ?? null
  const rrdPoints = nodeRrd?.points ?? []
  const multiNode = (overview?.nodes.length ?? 0) > 1

  const confirmRequest: ConfirmActionRequest | null = pendingAction
    ? {
        title: `${copy.confirmTitle}: ${actionButtonLabel(pendingAction.action)}`,
        description: pendingAction.preview.summary,
        risk: pendingAction.preview.risk,
        targetLabel: copy.confirmTarget,
        targetValue: pendingAction.preview.target,
        confirmButtonLabel: copy.confirmBtn,
        cancelButtonLabel: copy.cancelBtn,
        warningBanner: pendingAction.preview.warnings.length > 0
          ? pendingAction.preview.warnings.join(" · ")
          : undefined,
      }
    : null

  const guestToolbar = (
    <div className="inline-flex rounded-md border border-line bg-panel p-0.5">
      {(
        [
          { id: "all", label: copy.kindAll },
          { id: "qemu", label: copy.kindQemu },
          { id: "lxc", label: copy.kindLxc },
        ] as const
      ).map((opt) => (
        <button
          key={opt.id}
          type="button"
          onClick={() => setKindFilter(opt.id)}
          className={`rounded px-2 py-0.5 text-xs font-medium transition-colors ${
            kindFilter === opt.id ? "bg-accent-soft text-accent" : "text-muted hover:text-ink"
          }`}
        >
          {opt.label}
        </button>
      ))}
    </div>
  )

  return (
    <div className="space-y-4">
      <PageHeader
        title={copy.title}
        meta={
          <>
            {multiNode ? (
              <div className="inline-flex flex-wrap items-center gap-1" role="group" aria-label={copy.nodeSelector}>
                {overview?.nodes.map((node) => {
                  const active = node.node === selectedNode
                  return (
                    <button
                      key={node.node}
                      type="button"
                      onClick={() => setSelectedNode(node.node)}
                      className={`inline-flex items-center gap-1.5 rounded border px-2 py-0.5 text-xs font-medium transition-colors ${
                        active
                          ? "border-accent/40 bg-accent-soft text-accent"
                          : "border-line bg-panel text-muted hover:text-ink"
                      }`}
                    >
                      <Server className="h-3 w-3" aria-hidden="true" />
                      <span>{node.node}</span>
                      <Status value={node.status} variant="dot" label="" />
                    </button>
                  )
                })}
              </div>
            ) : activeNode ? (
              <Status
                value={activeNode.status}
                variant="dot"
                label={`${activeNode.node} · ${activeNode.status === "online" ? copy.online : activeNode.status}`}
              />
            ) : null}
            {activeNode ? (
              <>
                <span aria-hidden="true">·</span>
                <span className="font-mono">PVE {activeNode.pve_version}</span>
                <span aria-hidden="true">·</span>
                <span>
                  {copy.uptimePrefix} {formatUptime(activeNode.uptime_seconds, locale)}
                </span>
                <span aria-hidden="true">·</span>
                <span className="tabular-nums">
                  {overview?.counts.vms_running ?? 0}/{overview?.counts.vms_total ?? 0} VM ·{" "}
                  {overview?.counts.lxcs_running ?? 0}/{overview?.counts.lxcs_total ?? 0} LXC
                </span>
              </>
            ) : null}
            {overview?.read_only ? <Badge tone="warning">{copy.readOnlyBadge}</Badge> : null}
          </>
        }
        actions={
          <div className="flex flex-wrap items-center gap-1.5">
            {overview?.console_web_url ? (
              <a
                href={overview.console_web_url}
                target="_blank"
                rel="noreferrer"
                className="inline-flex h-8 items-center gap-1.5 rounded-md border border-line bg-panel px-2.5 text-xs font-medium text-ink transition-colors hover:bg-neutral-soft"
              >
                <span>{copy.openConsole}</span>
                <ExternalLink className="h-3.5 w-3.5 text-muted" aria-hidden="true" />
              </a>
            ) : null}
            <Button
              type="button"
              variant="secondary"
              size="small"
              disabled={loading || nodeLoading}
              aria-label={copy.refresh}
              title={copy.refresh}
              onClick={() => {
                void loadOverview()
                if (selectedNode) void loadNodeDetails(selectedNode, timeframe)
              }}
              className="h-8 w-8 p-0"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading || nodeLoading ? "animate-spin" : ""}`} aria-hidden="true" />
            </Button>
          </div>
        }
      />

      {notice ? (
        <div role="status" className="flex items-center justify-between rounded-lg border border-success/25 bg-success-soft px-3.5 py-2 text-xs text-success-ink">
          <span>{notice}</span>
          <button type="button" onClick={() => setNotice(null)} className="font-semibold hover:underline">
            {copy.close}
          </button>
        </div>
      ) : null}

      {error ? (
        <div role="alert" className="rounded-lg border border-danger/25 bg-danger-soft px-3.5 py-2.5 text-xs text-danger-ink">
          {error}
        </div>
      ) : null}

      {activeNode ? (
        <section className="space-y-2">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-xs font-semibold text-muted">{copy.nodePerformance}</h2>
            <TimeframePills value={timeframe} onChange={setTimeframe} copy={copy} />
          </div>
          <RrdStatTiles
            cpuPct={activeNode.cpu_ratio * 100}
            cpuMeta={`${activeNode.max_cpu} ${copy.coresUnit}`}
            cpuRatio={activeNode.cpu_ratio}
            memUsedBytes={activeNode.mem_used_bytes}
            memTotalBytes={activeNode.mem_total_bytes}
            points={rrdPoints}
            copy={copy}
            testId="proxmox-node-summary"
          />
          {nodeErrors.rrd ? (
            <p role="alert" className="rounded-md bg-danger-soft px-3 py-2 text-xs text-danger-ink">
              {nodeErrors.rrd}
            </p>
          ) : null}
        </section>
      ) : null}

      <section className="space-y-2" data-testid="proxmox-storage-pools">
        <div className="flex items-center justify-between gap-2">
          <h2 className="text-xs font-semibold text-muted">{copy.storageHeading}</h2>
        </div>
        {nodeErrors.storage ? (
          <p role="alert" className="rounded-md bg-danger-soft px-3 py-2 text-xs text-danger-ink">
            {nodeErrors.storage}
          </p>
        ) : null}
        {(storages?.storages ?? []).length === 0 ? (
          <p className="rounded-lg border border-line bg-panel px-4 py-3 text-center text-xs text-muted">
            {copy.storageEmpty}
          </p>
        ) : (
          <div className="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-[repeat(auto-fit,minmax(210px,1fr))]">
            {(storages?.storages ?? []).map((pool) => {
              const pct = Math.min(100, Math.max(0, pool.used_fraction * 100))
              return (
                <div
                  key={pool.storage}
                  className="space-y-1.5 rounded-lg border border-line bg-panel px-3.5 py-2.5 shadow-panel"
                >
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex min-w-0 items-center gap-1.5">
                      <HardDrive className="h-3.5 w-3.5 shrink-0 text-accent" aria-hidden="true" />
                      <span className="truncate font-mono text-xs font-semibold text-ink">{pool.storage}</span>
                      <span className="shrink-0 text-[11px] text-muted">{pool.type}</span>
                    </div>
                    <Status
                      value={pool.active ? "online" : "offline"}
                      variant="dot"
                      label={pool.active ? copy.active : copy.inactive}
                    />
                  </div>
                  <div className="h-1.5 w-full overflow-hidden rounded-sm bg-neutral-soft">
                    <div
                      className={`h-full transition-all ${storageBarTone(pool.used_fraction)}`}
                      style={{ width: `${pct.toFixed(1)}%` }}
                    />
                  </div>
                  <div className="flex items-center justify-between gap-2 text-[11px] tabular-nums text-muted">
                    <span>
                      {formatBytes(pool.used_bytes)} / {formatBytes(pool.total_bytes)} ({pct.toFixed(0)}%)
                    </span>
                    <span>
                      {copy.storageAvail} {formatBytes(pool.avail_bytes)}
                    </span>
                  </div>
                </div>
              )
            })}
          </div>
        )}
      </section>

      <div className="flex items-center gap-1 border-b border-line" role="tablist">
        {(
          [
            { id: "guests", label: copy.tabGuests, icon: Server },
            { id: "tasks", label: copy.tabTasks, icon: ListChecks },
            { id: "syslog", label: copy.tabSyslog, icon: ScrollText },
          ] as const
        ).map(({ id, label, icon: Icon }) => (
          <button
            key={id}
            type="button"
            role="tab"
            aria-selected={tab === id}
            onClick={() => setTab(id)}
            className={`-mb-px inline-flex items-center gap-1.5 border-b-2 px-3 py-2 text-xs font-medium transition-colors ${
              tab === id
                ? "border-accent text-ink"
                : "border-transparent text-muted hover:text-ink"
            }`}
          >
            <Icon className="h-3.5 w-3.5" aria-hidden="true" />
            <span>{label}</span>
          </button>
        ))}
      </div>

      {tab === "guests" ? (
        <div className="space-y-2.5">
          {nodeErrors.guests ? (
            <p role="alert" className="rounded-md bg-danger-soft px-3 py-2 text-xs text-danger-ink">
              {nodeErrors.guests}
            </p>
          ) : null}
          <DataTable
            columns={guestColumns}
            rows={filteredGuests}
            rowKey={(row) => `${row.kind}-${row.vmid}`}
            density="compact"
            searchable
            searchPlaceholder={copy.searchGuests}
            toolbar={guestToolbar}
            loading={nodeLoading}
            emptyTitle={copy.emptyGuestsTitle}
            initialSortColumnId="vmid"
            onRowClick={(row) => openGuestSheet(row, "overview")}
            data-testid="proxmox-guests-table"
          />
        </div>
      ) : null}

      {tab === "tasks" ? (
        <div className="space-y-2.5">
          {nodeErrors.tasks ? (
            <p role="alert" className="rounded-md bg-danger-soft px-3 py-2 text-xs text-danger-ink">
              {nodeErrors.tasks}
            </p>
          ) : null}
          <DataTable
            columns={taskColumns}
            rows={tasks}
            rowKey={(row) => row.upid}
            density="compact"
            searchable
            loading={nodeLoading}
            emptyTitle={copy.emptyTasksTitle}
            onRowClick={(task) => void inspectTask(task)}
            data-testid="proxmox-tasks-table"
          />
        </div>
      ) : null}

      {tab === "syslog" ? (
        <LogViewer
          title={`${copy.syslogTitle} · ${selectedNode}`}
          lines={syslogLines}
          loading={nodeLoading}
          error={nodeErrors.syslog ?? null}
          emptyMessage={copy.syslogEmpty}
          downloadFileName={`${selectedNode}-syslog.log`}
        />
      ) : null}

      <Sheet
        open={guestSheet !== null}
        onClose={() => setGuestSheet(null)}
        title={guestSheet ? guestSheet.guest.name : ""}
        size="xl"
        data-testid="proxmox-guest-sheet"
        meta={
          guestSheet ? (
            <div data-rf-plugin="proxmox" className="flex flex-wrap items-center gap-2">
              <Badge tone="neutral">
                {guestSheet.guest.kind.toUpperCase()} {guestSheet.guest.vmid}
              </Badge>
              <Status value={guestSheet.guest.status} />
              <span className="font-mono text-xs tabular-nums">
                {guestSheet.guest.cpus}c · {formatBytes(guestSheet.guest.mem_total_bytes)}
              </span>
            </div>
          ) : null
        }
        actions={
          guestSheet ? (
            <div data-rf-plugin="proxmox" className="flex items-center gap-1.5">
              {guestSheet.guest.console_url ? (
                <a
                  href={guestSheet.guest.console_url}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex h-8 items-center gap-1.5 rounded-md border border-line bg-panel px-2.5 text-xs font-medium text-ink transition-colors hover:bg-neutral-soft"
                >
                  <span>{copy.openNoVnc}</span>
                  <ExternalLink className="h-3.5 w-3.5 text-muted" aria-hidden="true" />
                </a>
              ) : null}
            </div>
          ) : null
        }
      >
        {guestSheet ? (
          <div data-rf-plugin="proxmox" className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line">
              <div className="flex items-center gap-1" role="tablist">
                <button
                  type="button"
                  role="tab"
                  aria-selected={guestSheet.tab === "overview"}
                  onClick={() => setGuestSheet((prev) => (prev ? { ...prev, tab: "overview" } : prev))}
                  className={`-mb-px inline-flex items-center gap-1.5 border-b-2 px-3 py-2 text-xs font-medium transition-colors ${
                    guestSheet.tab === "overview"
                      ? "border-accent text-ink"
                      : "border-transparent text-muted hover:text-ink"
                  }`}
                >
                  <Activity className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{copy.sheetTabOverview}</span>
                </button>
                {guestSheet.guest.kind === "lxc" && guestSheet.guest.terminal_available && selectedNode ? (
                  <button
                    type="button"
                    role="tab"
                    aria-selected={guestSheet.tab === "terminal"}
                    onClick={() => setGuestSheet((prev) => (prev ? { ...prev, tab: "terminal" } : prev))}
                    className={`-mb-px inline-flex items-center gap-1.5 border-b-2 px-3 py-2 text-xs font-medium transition-colors ${
                      guestSheet.tab === "terminal"
                        ? "border-accent text-ink"
                        : "border-transparent text-muted hover:text-ink"
                    }`}
                  >
                    <Terminal className="h-3.5 w-3.5" aria-hidden="true" />
                    <span>{copy.sheetTabTerminal}</span>
                  </button>
                ) : null}
              </div>

              {guestSheet.tab === "overview" ? (
                <div className="pb-1.5">
                  <TimeframePills
                    value={timeframe}
                    onChange={(nextTf) => {
                      setTimeframe(nextTf)
                      void loadGuestRrd(guestSheet.guest, nextTf)
                    }}
                    copy={copy}
                  />
                </div>
              ) : null}
            </div>

            {guestSheet.tab === "overview" ? (
              <div className="space-y-4" data-testid="proxmox-guest-rrd-panel">
                {guestRrdError ? (
                  <p role="alert" className="rounded-md bg-danger-soft px-3 py-2 text-xs text-danger-ink">
                    {guestRrdError}
                  </p>
                ) : null}
                <RrdStatTiles
                  cpuPct={guestSheet.guest.cpu_ratio * 100}
                  cpuMeta={`${guestSheet.guest.cpus} ${copy.coresUnit}`}
                  cpuRatio={guestSheet.guest.cpu_ratio}
                  memUsedBytes={guestSheet.guest.mem_used_bytes}
                  memTotalBytes={guestSheet.guest.mem_total_bytes}
                  points={guestRrd?.points ?? []}
                  copy={copy}
                />
                {guestSheet.guest.allowed_actions.length > 0 ? (
                  <div className="flex flex-wrap items-center gap-2 border-t border-line pt-3">
                    {guestSheet.guest.allowed_actions.map((act) => (
                      <Button
                        key={act}
                        type="button"
                        variant="secondary"
                        size="small"
                        onClick={() => void previewGuestAction(guestSheet.guest, act as GuestAction)}
                        className={act === "stop" ? "text-danger-ink hover:bg-danger-soft" : undefined}
                      >
                        {actionButtonLabel(act)}
                      </Button>
                    ))}
                  </div>
                ) : null}
              </div>
            ) : (
              <div data-testid="proxmox-lxc-terminal-panel">
                <TerminalPane
                  title={`${selectedNode} · CT ${guestSheet.guest.vmid}`}
                  connection={terminalConnection}
                  className="h-[calc(100vh-11.5rem)] min-h-[480px]"
                  minHeight={420}
                />
              </div>
            )}
          </div>
        ) : null}
      </Sheet>

      <Sheet
        open={selectedTask !== null}
        onClose={() => setSelectedTask(null)}
        title={selectedTask ? `${copy.taskLogTitle}: ${selectedTask.type}` : copy.taskLogTitle}
        size="lg"
        data-testid="proxmox-task-log-panel"
        meta={
          selectedTask ? (
            <span data-rf-plugin="proxmox" className="font-mono text-[11px] text-muted">
              {selectedTask.upid}
            </span>
          ) : null
        }
      >
        {selectedTask ? (
          <div data-rf-plugin="proxmox">
            <LogViewer
              title={taskLog ? `${taskLog.state} · ${taskLog.exitstatus ?? "—"}` : copy.taskLogLoading}
              lines={taskLogLines}
              loading={taskLogLoading}
              error={taskLogError}
              downloadFileName={`pve-task-${selectedTask.type}.log`}
            />
          </div>
        ) : null}
      </Sheet>

      <ConfirmActionDialog
        open={pendingAction !== null}
        request={confirmRequest}
        pending={actionExecuting}
        error={actionError}
        onConfirm={() => void confirmGuestAction()}
        onCancel={() => {
          if (!actionExecuting) {
            setPendingAction(null)
            setActionError(null)
          }
        }}
      />
    </div>
  )
}
