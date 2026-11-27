import {
  Badge,
  Button,
  Card,
  CardContent,
  CardHeader,
  ConfirmActionDialog,
  DataTable,
  LogViewer,
  PageHeader,
  StatePanel,
  TerminalPane,
  apiFetch,
  createWebSocketUrl,
  useLocale,
  type ConfirmActionRequest,
  type DataTableColumn,
  type LogLine,
  type PluginPageProps,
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
  X,
} from "lucide-react"
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { RrdSparkline } from "./RrdSparkline"
import { formatBytes, formatEpoch, formatUptime } from "./format"
import { getProxmoxCopy } from "./i18n"
import type {
  ActionExecuteResponse,
  ActionPreviewResponse,
  GuestAction,
  GuestKind,
  ProxmoxGuest,
  ProxmoxGuestsResponse,
  ProxmoxOverviewResponse,
  ProxmoxRrdResponse,
  ProxmoxStorageResponse,
  ProxmoxSyslogResponse,
  ProxmoxTask,
  ProxmoxTaskLogResponse,
  ProxmoxTasksResponse,
  RrdTimeframe,
} from "./types"

type ProxmoxTab = "guests" | "tasks" | "syslog"

interface PendingGuestAction {
  guest: ProxmoxGuest
  action: GuestAction
  preview: ActionPreviewResponse
}

export function ProxmoxPage(_props: PluginPageProps) {
  const { locale } = useLocale()
  const copy = getProxmoxCopy(locale)

  const [overview, setOverview] = useState<ProxmoxOverviewResponse | null>(null)
  const [selectedNode, setSelectedNode] = useState<string>("")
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

  const [terminalGuest, setTerminalGuest] = useState<ProxmoxGuest | null>(null)
  const [rrdGuest, setRrdGuest] = useState<ProxmoxGuest | null>(null)
  const [guestRrd, setGuestRrd] = useState<ProxmoxRrdResponse | null>(null)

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
    // Clear node-scoped drawers when switching nodes.
    setTerminalGuest(null)
    setRrdGuest(null)
    setGuestRrd(null)
    setSelectedTask(null)
    setTaskLog(null)
    setTaskLogError(null)
  }, [selectedNode])

  useEffect(() => {
    if (overview?.configured && selectedNode) {
      void loadNodeDetails(selectedNode, timeframe)
    }
  }, [loadNodeDetails, overview?.configured, selectedNode, timeframe])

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

  const inspectGuestRrd = useCallback(
    async (guest: ProxmoxGuest) => {
      if (!selectedNode) return
      const reqId = ++guestRrdRequestIdRef.current
      setRrdGuest(guest)
      setGuestRrd(null)
      try {
        const data = await apiFetch<ProxmoxRrdResponse>(
          `/plugins/proxmox/nodes/${encodeURIComponent(selectedNode)}/${guest.kind}/${guest.vmid}/rrd?timeframe=${timeframe}`,
        )
        if (reqId !== guestRrdRequestIdRef.current) return
        setGuestRrd(data)
      } catch (err) {
        if (reqId !== guestRrdRequestIdRef.current) return
        setError(err instanceof Error ? err.message : copy.errorFallback)
      }
    },
    [copy.errorFallback, selectedNode, timeframe],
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
      setError(err instanceof Error ? err.message : "Action failed")
    } finally {
      setActionExecuting(false)
    }
  }, [copy.auditRecorded, loadNodeDetails, loadOverview, pendingAction, selectedNode, timeframe])

  const terminalConnection = useMemo(() => {
    if (!terminalGuest || !selectedNode) return null
    return {
      wsUrl: createWebSocketUrl(
        `/plugins/proxmox/ws/nodes/${encodeURIComponent(selectedNode)}/lxc/${terminalGuest.vmid}/terminal`,
      ),
    }
  }, [selectedNode, terminalGuest?.vmid])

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
        header: copy.colVmid,
        accessor: (row) => row.vmid,
        numeric: true,
        cell: (row) => <span className="font-mono text-xs font-semibold tabular-nums text-ink">{row.vmid}</span>,
      },
      {
        id: "name",
        header: copy.colName,
        accessor: (row) => `${row.name} ${row.tags.join(" ")}`,
        cell: (row) => (
          <div>
            <span className="font-semibold text-ink">{row.name}</span>
            {row.tags.length > 0 ? (
              <div className="mt-1 flex flex-wrap gap-1">
                {row.tags.map((tag) => (
                  <Badge key={tag} tone="neutral">
                    {tag}
                  </Badge>
                ))}
              </div>
            ) : null}
          </div>
        ),
      },
      {
        id: "kind",
        header: copy.colKind,
        accessor: (row) => row.kind,
        cell: (row) => <Badge tone="neutral">{row.kind.toUpperCase()}</Badge>,
      },
      {
        id: "status",
        header: copy.colStatus,
        accessor: (row) => row.status,
        cell: (row) => (
          <Badge tone={row.status === "running" ? "success" : "neutral"}>{row.status}</Badge>
        ),
      },
      {
        id: "cpu",
        header: copy.colCpu,
        accessor: (row) => row.cpu_ratio,
        numeric: true,
        cell: (row) => (
          <span className="font-mono text-xs tabular-nums text-ink">
            {(row.cpu_ratio * 100).toFixed(1)}% / {row.cpus}c
          </span>
        ),
      },
      {
        id: "ram",
        header: copy.colRam,
        accessor: (row) => row.mem_used_bytes,
        numeric: true,
        cell: (row) => (
          <span className="font-mono text-xs tabular-nums text-ink">
            {formatBytes(row.mem_used_bytes)} / {formatBytes(row.mem_total_bytes)}
          </span>
        ),
      },
      {
        id: "disk",
        header: copy.colDisk,
        accessor: (row) => row.disk_used_bytes,
        numeric: true,
        cell: (row) => (
          <span className="font-mono text-xs tabular-nums text-muted">
            {formatBytes(row.disk_used_bytes)} / {formatBytes(row.disk_total_bytes)}
          </span>
        ),
      },
      {
        id: "uptime",
        header: copy.colUptime,
        accessor: (row) => row.uptime_seconds,
        numeric: true,
        cell: (row) => (
          <span className="font-mono text-xs tabular-nums text-muted">
            {formatUptime(row.uptime_seconds)}
          </span>
        ),
      },
      {
        id: "actions",
        header: copy.colActions,
        align: "right",
        cell: (row) => (
          <div className="flex flex-wrap items-center justify-end gap-1.5">
            {row.allowed_actions.map((act) => (
              <Button
                key={act}
                type="button"
                variant={act === "stop" ? "danger" : "secondary"}
                size="small"
                onClick={() => void previewGuestAction(row, act as GuestAction)}
              >
                {actionButtonLabel(act)}
              </Button>
            ))}
            <Button
              type="button"
              variant="ghost"
              size="small"
              onClick={() => void inspectGuestRrd(row)}
            >
              <Activity className="h-3.5 w-3.5" aria-hidden="true" />
              {copy.inspectRrd}
            </Button>
            {row.kind === "lxc" && row.terminal_available && selectedNode ? (
              <Button
                type="button"
                variant="primary"
                size="small"
                onClick={() => setTerminalGuest(row)}
              >
                <Terminal className="h-3.5 w-3.5" aria-hidden="true" />
                {copy.openTerminal}
              </Button>
            ) : null}
            {row.console_url ? (
              <a
                href={row.console_url}
                target="_blank"
                rel="noreferrer"
                className="inline-flex h-9 items-center gap-1 rounded-md border border-line bg-panel px-2.5 text-xs font-medium text-ink transition-colors hover:bg-neutral-soft"
              >
                <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
                {copy.openNoVnc}
              </a>
            ) : null}
          </div>
        ),
      },
    ],
    [actionButtonLabel, copy, inspectGuestRrd, previewGuestAction, selectedNode],
  )

  const taskColumns = useMemo<DataTableColumn<ProxmoxTask>[]>(
    () => [
      {
        id: "type",
        header: copy.colTaskType,
        accessor: (row) => row.type,
        cell: (row) => <span className="font-mono text-xs font-semibold text-ink">{row.type}</span>,
      },
      {
        id: "vmid",
        header: copy.colVmid,
        accessor: (row) => row.vmid ?? "",
        numeric: true,
        cell: (row) => <span className="font-mono text-xs tabular-nums text-muted">{row.vmid || "—"}</span>,
      },
      {
        id: "user",
        header: copy.colTaskUser,
        accessor: (row) => row.user,
        cell: (row) => <span className="text-xs text-ink">{row.user}</span>,
      },
      {
        id: "state",
        header: copy.colTaskState,
        accessor: (row) => row.state,
        cell: (row) => (
          <Badge tone={row.state === "running" ? "warning" : "neutral"}>{row.state}</Badge>
        ),
      },
      {
        id: "status",
        header: copy.colTaskStatus,
        accessor: (row) => row.status,
        cell: (row) => (
          <Badge tone={row.status === "OK" ? "success" : row.status ? "danger" : "neutral"}>
            {row.status || "—"}
          </Badge>
        ),
      },
      {
        id: "starttime",
        header: copy.colTaskTime,
        accessor: (row) => row.starttime,
        numeric: true,
        cell: (row) => (
          <span className="font-mono text-xs tabular-nums text-muted">
            {formatEpoch(row.starttime, locale)}
          </span>
        ),
      },
      {
        id: "upid",
        header: copy.colUpid,
        accessor: (row) => row.upid,
        cell: (row) => (
          <span className="block max-w-xs truncate font-mono text-[11px] text-muted">{row.upid}</span>
        ),
      },
    ],
    [copy, locale],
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
    return <StatePanel kind="loading" title={copy.loadingTitle} description={copy.loadingDescription} />
  }

  if (error && !overview) {
    return <StatePanel kind="error" title={copy.errorTitle} description={error} onRetry={loadOverview} />
  }

  if (overview && !overview.configured) {
    return <StatePanel kind="empty" title={copy.unconfiguredTitle} description={copy.unconfiguredDescription} />
  }

  const activeNode = overview?.nodes.find((n) => n.node === selectedNode) ?? overview?.nodes[0] ?? null
  const rrdPoints = nodeRrd?.points ?? []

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

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow={copy.eyebrow}
        title={copy.title}
        description={copy.description}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            {overview?.read_only ? <Badge tone="warning">{copy.readOnlyBadge}</Badge> : null}
            {overview?.console_web_url ? (
              <a
                href={overview.console_web_url}
                target="_blank"
                rel="noreferrer"
                className="inline-flex h-10 items-center gap-2 rounded-md border border-line bg-panel px-4 text-sm font-medium text-ink transition-colors hover:bg-neutral-soft"
              >
                <ExternalLink className="h-4 w-4" aria-hidden="true" />
                {copy.openConsole}
              </a>
            ) : null}
            <Button
              variant="secondary"
              disabled={loading || nodeLoading}
              onClick={() => {
                void loadOverview()
                if (selectedNode) void loadNodeDetails(selectedNode, timeframe)
              }}
            >
              <RefreshCw className={`h-4 w-4 ${loading || nodeLoading ? "animate-spin" : ""}`} aria-hidden="true" />
              {copy.refresh}
            </Button>
          </div>
        }
      />

      {notice ? (
        <div role="status" className="flex items-center justify-between rounded-lg border border-success-ink/20 bg-success-soft px-4 py-2.5 text-xs text-success-ink">
          <span>{notice}</span>
          <button type="button" onClick={() => setNotice(null)} className="font-semibold hover:underline">
            {copy.close}
          </button>
        </div>
      ) : null}

      {error ? (
        <div role="alert" className="rounded-lg border border-danger-ink/20 bg-danger-soft px-4 py-3 text-xs text-danger-ink">
          {error}
        </div>
      ) : null}

      {(overview?.nodes ?? []).length > 0 ? (
        <div className="flex flex-wrap items-center gap-2" role="group" aria-label={copy.nodeSelector}>
          {overview?.nodes.map((node) => {
            const active = node.node === selectedNode
            return (
              <button
                key={node.node}
                type="button"
                onClick={() => setSelectedNode(node.node)}
                className={`inline-flex items-center gap-2 rounded-md border px-3 py-1.5 text-xs font-semibold transition-colors ${
                  active
                    ? "border-accent bg-accent-soft text-accent"
                    : "border-line bg-panel text-muted hover:bg-neutral-soft hover:text-ink"
                }`}
              >
                <Server className="h-3.5 w-3.5" aria-hidden="true" />
                <span>{node.node}</span>
                <Badge tone={node.status === "online" ? "success" : "danger"}>{node.status}</Badge>
              </button>
            )
          })}
        </div>
      ) : null}

      {activeNode ? (
        <section className="overflow-hidden rounded-lg border border-line bg-panel" data-testid="proxmox-node-summary">
          <div className="grid grid-cols-2 md:grid-cols-6">
            <div className="border-b border-line px-4 py-3.5 odd:border-r md:border-b-0 md:border-r">
              <p className="text-[11px] text-muted">{copy.cpuUsage}</p>
              <p className="mt-1 text-lg font-semibold tabular-nums text-ink">
                {(activeNode.cpu_ratio * 100).toFixed(1)}%
              </p>
              <p className="text-[11px] text-muted tabular-nums">{activeNode.max_cpu} cores</p>
            </div>
            <div className="border-b border-line px-4 py-3.5 md:border-b-0 md:border-r">
              <p className="text-[11px] text-muted">{copy.memUsage}</p>
              <p className="mt-1 text-lg font-semibold tabular-nums text-ink">
                {formatBytes(activeNode.mem_used_bytes)}
              </p>
              <p className="text-[11px] text-muted tabular-nums">
                / {formatBytes(activeNode.mem_total_bytes)}
              </p>
            </div>
            <div className="border-b border-line px-4 py-3.5 odd:border-r md:border-b-0 md:border-r">
              <p className="text-[11px] text-muted">{copy.uptime}</p>
              <p className="mt-1 text-lg font-semibold tabular-nums text-ink">
                {formatUptime(activeNode.uptime_seconds)}
              </p>
            </div>
            <div className="border-b border-line px-4 py-3.5 md:border-b-0 md:border-r">
              <p className="text-[11px] text-muted">{copy.pveVersion}</p>
              <p className="mt-1 font-mono text-sm font-semibold text-ink">{activeNode.pve_version}</p>
            </div>
            <div className="border-r border-line px-4 py-3.5">
              <p className="text-[11px] text-muted">{copy.vmsSummary}</p>
              <p className="mt-1 text-lg font-semibold tabular-nums text-ink">
                {overview?.counts.vms_running ?? 0} / {overview?.counts.vms_total ?? 0}
              </p>
            </div>
            <div className="px-4 py-3.5">
              <p className="text-[11px] text-muted">{copy.lxcsSummary}</p>
              <p className="mt-1 text-lg font-semibold tabular-nums text-ink">
                {overview?.counts.lxcs_running ?? 0} / {overview?.counts.lxcs_total ?? 0}
              </p>
            </div>
          </div>
        </section>
      ) : null}

      <section className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-semibold text-ink">{copy.rrdHeading}</h2>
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
                onClick={() => setTimeframe(tf.id)}
                className={`rounded px-2.5 py-1 text-xs font-medium ${
                  timeframe === tf.id ? "bg-accent-soft text-accent" : "text-muted hover:text-ink"
                }`}
              >
                {tf.label}
              </button>
            ))}
          </div>
        </div>
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <RrdSparkline
            label={copy.rrdCpu}
            values={rrdPoints.map((p) => p.cpu_ratio * 100)}
            unit="%"
          />
          <RrdSparkline
            label={copy.rrdMem}
            values={rrdPoints.map((p) => p.mem_used_bytes / (1024 ** 3))}
            unit="GiB"
          />
          <RrdSparkline
            label={copy.rrdNetIn}
            values={rrdPoints.map((p) => p.netin_bps / 1024)}
            unit="KB/s"
          />
          <RrdSparkline
            label={copy.rrdNetOut}
            values={rrdPoints.map((p) => p.netout_bps / 1024)}
            unit="KB/s"
          />
        </div>
        {nodeErrors.rrd ? (
          <p role="alert" className="rounded-md bg-danger-soft px-3 py-2 text-xs text-danger-ink">
            {nodeErrors.rrd}
          </p>
        ) : null}
      </section>

      <section className="space-y-3" data-testid="proxmox-storage-pools">
        <h2 className="text-sm font-semibold text-ink">{copy.storageHeading}</h2>
        {nodeErrors.storage ? (
          <p role="alert" className="rounded-md bg-danger-soft px-3 py-2 text-xs text-danger-ink">
            {nodeErrors.storage}
          </p>
        ) : null}
        {(storages?.storages ?? []).length === 0 ? (
          <p className="rounded-lg border border-line bg-panel px-4 py-6 text-center text-xs text-muted">
            {copy.storageEmpty}
          </p>
        ) : (
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {(storages?.storages ?? []).map((pool) => {
              const pct = Math.min(100, Math.max(0, pool.used_fraction * 100))
              return (
                <Card key={pool.storage}>
                  <CardContent className="space-y-2.5 py-4">
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <HardDrive className="h-4 w-4 text-accent" aria-hidden="true" />
                        <span className="font-mono text-xs font-semibold text-ink">{pool.storage}</span>
                        <span className="text-[11px] text-muted">{pool.type}</span>
                      </div>
                      <Badge tone={pool.active ? "success" : "danger"}>
                        {pool.active ? copy.active : copy.inactive}
                      </Badge>
                    </div>
                    <div className="h-2 w-full overflow-hidden rounded-full bg-neutral-soft">
                      <div
                        className="h-full rounded-full bg-accent transition-all"
                        style={{ width: `${pct.toFixed(1)}%` }}
                      />
                    </div>
                    <div className="flex items-center justify-between text-[11px] tabular-nums text-muted">
                      <span>
                        {formatBytes(pool.used_bytes)} / {formatBytes(pool.total_bytes)} ({pct.toFixed(1)}%)
                      </span>
                      <span>
                        {copy.storageAvail}: {formatBytes(pool.avail_bytes)}
                      </span>
                    </div>
                  </CardContent>
                </Card>
              )
            })}
          </div>
        )}
      </section>

      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-line pb-2">
        <div className="flex flex-wrap gap-2" role="tablist">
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
              className={`inline-flex items-center gap-2 rounded-md px-3.5 py-2 text-xs font-semibold transition-colors ${
                tab === id
                  ? "bg-accent-soft text-accent"
                  : "text-muted hover:bg-neutral-soft hover:text-ink"
              }`}
            >
              <Icon className="h-3.5 w-3.5" aria-hidden="true" />
              {label}
            </button>
          ))}
        </div>

        {tab === "guests" ? (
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
                className={`rounded px-2.5 py-1 text-xs font-medium ${
                  kindFilter === opt.id ? "bg-accent-soft text-accent" : "text-muted hover:text-ink"
                }`}
              >
                {opt.label}
              </button>
            ))}
          </div>
        ) : null}
      </div>

      {tab === "guests" ? (
        <div className="space-y-3">
          {nodeErrors.guests ? (
            <p role="alert" className="rounded-md bg-danger-soft px-3 py-2 text-xs text-danger-ink">
              {nodeErrors.guests}
            </p>
          ) : null}
          <DataTable
            columns={guestColumns}
            rows={filteredGuests}
            rowKey={(row) => `${row.kind}-${row.vmid}`}
            searchable
            searchPlaceholder={copy.searchGuests}
            loading={nodeLoading}
            emptyTitle={copy.emptyGuestsTitle}
            emptyDescription={copy.emptyGuestsDesc}
            initialSortColumnId="vmid"
            data-testid="proxmox-guests-table"
          />
        </div>
      ) : null}

      {tab === "tasks" ? (
        <div className="space-y-4">
          {nodeErrors.tasks ? (
            <p role="alert" className="rounded-md bg-danger-soft px-3 py-2 text-xs text-danger-ink">
              {nodeErrors.tasks}
            </p>
          ) : null}
          <DataTable
            columns={taskColumns}
            rows={tasks}
            rowKey={(row) => row.upid}
            searchable
            loading={nodeLoading}
            emptyTitle={copy.emptyTasksTitle}
            emptyDescription={copy.emptyTasksDesc}
            onRowClick={(task) => void inspectTask(task)}
            data-testid="proxmox-tasks-table"
          />
          {selectedTask ? (
            <Card data-testid="proxmox-task-log-panel">
              <CardHeader className="flex flex-row items-center justify-between space-y-0">
                <div>
                  <h3 className="text-sm font-semibold text-ink">
                    {copy.taskLogTitle}: {selectedTask.type}
                  </h3>
                  <p className="font-mono text-[11px] text-muted">{selectedTask.upid}</p>
                </div>
                <Button type="button" variant="ghost" size="small" onClick={() => setSelectedTask(null)}>
                  <X className="h-4 w-4" aria-hidden="true" />
                  {copy.close}
                </Button>
              </CardHeader>
              <CardContent>
                <LogViewer
                  title={taskLog ? `${taskLog.state} · ${taskLog.exitstatus}` : copy.taskLogLoading}
                  lines={taskLogLines}
                  loading={taskLogLoading}
                  error={taskLogError}
                  downloadFileName={`pve-task-${selectedTask.type}.log`}
                />
              </CardContent>
            </Card>
          ) : null}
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

      {rrdGuest ? (
        <Card data-testid="proxmox-guest-rrd-panel">
          <CardHeader className="flex flex-row items-center justify-between space-y-0">
            <h3 className="text-sm font-semibold text-ink">
              {copy.guestRrdTitle}: {rrdGuest.name} ({rrdGuest.kind}/{rrdGuest.vmid})
            </h3>
            <Button type="button" variant="ghost" size="small" onClick={() => setRrdGuest(null)}>
              <X className="h-4 w-4" aria-hidden="true" />
              {copy.close}
            </Button>
          </CardHeader>
          <CardContent className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <RrdSparkline
              label={copy.rrdCpu}
              values={(guestRrd?.points ?? []).map((p) => p.cpu_ratio * 100)}
              unit="%"
            />
            <RrdSparkline
              label={copy.rrdMem}
              values={(guestRrd?.points ?? []).map((p) => p.mem_used_bytes / (1024 ** 3))}
              unit="GiB"
            />
            <RrdSparkline
              label={copy.rrdNetIn}
              values={(guestRrd?.points ?? []).map((p) => p.netin_bps / 1024)}
              unit="KB/s"
            />
            <RrdSparkline
              label={copy.rrdNetOut}
              values={(guestRrd?.points ?? []).map((p) => p.netout_bps / 1024)}
              unit="KB/s"
            />
          </CardContent>
        </Card>
      ) : null}

      {terminalGuest && selectedNode && terminalConnection ? (
        <Card data-testid="proxmox-lxc-terminal-panel">
          <CardHeader className="flex flex-row items-center justify-between space-y-0">
            <h3 className="text-sm font-semibold text-ink">
              {copy.lxcTerminalTitle}: {terminalGuest.name} (CT {terminalGuest.vmid} @ {selectedNode})
            </h3>
            <Button type="button" variant="ghost" size="small" onClick={() => setTerminalGuest(null)}>
              <X className="h-4 w-4" aria-hidden="true" />
              {copy.close}
            </Button>
          </CardHeader>
          <CardContent>
            <TerminalPane
              title={`${selectedNode} · LXC ${terminalGuest.vmid}`}
              connection={terminalConnection}
            />
          </CardContent>
        </Card>
      ) : null}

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
