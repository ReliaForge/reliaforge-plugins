import {
  Badge,
  Button,
  ConfirmActionDialog,
  DataTable,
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
  type PluginPageProps,
  type RowActionMenuEntry,
  type StatGridProps,
} from "@reliaforge/plugin-sdk"
import {
  Activity,
  Archive,
  Camera,
  Disc,
  ExternalLink,
  HardDrive,
  ListChecks,
  RefreshCw,
  ScrollText,
  Server,
  Terminal,
} from "lucide-react"
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { useInRouterContext, useSearchParams } from "react-router-dom"
import { GuestAgentSection } from "./GuestAgentSection"
import { GuestSnapshotsSection } from "./GuestSnapshotsSection"
import { BackupsTabPanel, DisksTabPanel, TaskStatusBadge } from "./NodeHealthTabs"
import { StaticLogViewer, type StaticLogEntry } from "./StaticLogViewer"
import { formatBytes, formatRate, formatUptime } from "./format"
import {
  formatTaskExitStatus,
  formatTaskState,
  formatTaskType,
  getProxmoxCopy,
} from "./i18n"
import type {
  ActionExecuteResponse,
  ActionPreviewResponse,
  GuestAction,
  GuestKind,
  ProxmoxBackupJobItem,
  ProxmoxBackupsResponse,
  ProxmoxDisksResponse,
  ProxmoxGuest,
  ProxmoxGuestAgentResponse,
  ProxmoxGuestsResponse,
  ProxmoxOverviewResponse,
  ProxmoxRrdPoint,
  ProxmoxRrdResponse,
  ProxmoxSnapshotItem,
  ProxmoxSnapshotsResponse,
  ProxmoxStorageResponse,
  ProxmoxSyslogResponse,
  ProxmoxTask,
  ProxmoxTaskLogResponse,
  ProxmoxTasksResponse,
  RrdTimeframe,
} from "./types"

type ProxmoxTab = "guests" | "tasks" | "backups" | "disks" | "syslog"
type GuestSheetTab = "overview" | "snapshots" | "terminal"
type NodeErrorKey = "guests" | "storage" | "rrd" | "tasks" | "backups" | "disks" | "syslog"

interface PendingGuestAction {
  guest: ProxmoxGuest
  action: GuestAction
  preview: ActionPreviewResponse
  snapname?: string
}

interface PreviewActionOptions {
  snapname?: string
  description?: string
  include_ram?: boolean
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

function minMax(values: number[]): [number, number] | null {
  if (values.length === 0) return null
  return [Math.min(...values), Math.max(...values)]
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
  columns,
}: {
  cpuPct: number
  cpuMeta?: string
  cpuRatio: number
  memUsedBytes: number
  memTotalBytes: number
  points: ProxmoxRrdPoint[]
  copy: ReturnType<typeof getProxmoxCopy>
  testId?: string
  columns?: StatGridProps["columns"]
}) {
  const memRatio = memTotalBytes > 0 ? memUsedBytes / memTotalBytes : 0
  const latestPoint = points.length > 0 ? points[points.length - 1] : null
  const cpuSeries = points.map((p) => p.cpu_ratio * 100)
  const memSeries = points.map((p) => p.mem_used_bytes)
  const netInSeries = points.map((p) => p.netin_bps)
  const netOutSeries = points.map((p) => p.netout_bps)

  const cpuRange = minMax(cpuSeries)
  const memRange = minMax(memSeries)
  const netInRange = minMax(netInSeries)
  const netOutRange = minMax(netOutSeries)

  return (
    <StatGrid data-testid={testId} columns={columns}>
      <StatTile
        className="min-w-0"
        label={copy.rrdCpu}
        meta={cpuMeta}
        value={`${cpuPct.toFixed(1)}%`}
        tone={metricTone(cpuRatio)}
        detail={
          cpuRange
            ? `${cpuRange[0].toFixed(1)}% – ${cpuRange[1].toFixed(1)}%`
            : undefined
        }
        chart={
          <Sparkline
            values={cpuSeries}
            min={0}
            max={100}
            color={cpuRatio >= 0.8 ? "warning" : "accent"}
            label={copy.rrdCpu}
          />
        }
      />
      <StatTile
        className="min-w-0"
        label={copy.rrdMem}
        meta={`/ ${formatBytes(memTotalBytes)} (${(memRatio * 100).toFixed(0)}%)`}
        value={formatBytes(memUsedBytes)}
        tone={metricTone(memRatio)}
        detail={
          memRange
            ? `${formatBytes(memRange[0])} – ${formatBytes(memRange[1])}`
            : undefined
        }
        chart={
          <Sparkline
            values={memSeries}
            min={0}
            max={memTotalBytes > 0 ? memTotalBytes : undefined}
            color={metricTone(memRatio) === "default" ? "accent" : metricTone(memRatio)}
            label={copy.rrdMem}
          />
        }
      />
      <StatTile
        className="min-w-0"
        label={copy.rrdNetIn}
        value={latestPoint ? formatRate(latestPoint.netin_bps) : "—"}
        detail={
          netInRange
            ? `${formatRate(netInRange[0])} – ${formatRate(netInRange[1])}`
            : undefined
        }
        chart={
          <Sparkline
            values={netInSeries}
            min={0}
            color="info"
            label={copy.rrdNetIn}
          />
        }
      />
      <StatTile
        className="min-w-0"
        label={copy.rrdNetOut}
        value={latestPoint ? formatRate(latestPoint.netout_bps) : "—"}
        detail={
          netOutRange
            ? `${formatRate(netOutRange[0])} – ${formatRate(netOutRange[1])}`
            : undefined
        }
        chart={
          <Sparkline
            values={netOutSeries}
            min={0}
            color="accent"
            label={copy.rrdNetOut}
          />
        }
      />
    </StatGrid>
  )
}

const VALID_MAIN_TABS = new Set<ProxmoxTab>(["guests", "tasks", "backups", "disks", "syslog"])

function ProxmoxPageWithRouter() {
  const [searchParams] = useSearchParams()
  return <ProxmoxPageInner searchParams={searchParams} />
}

function ProxmoxPageStandalone() {
  const searchParams = useMemo(
    () => new URLSearchParams(typeof window !== "undefined" ? window.location.search : ""),
    [],
  )
  return <ProxmoxPageInner searchParams={searchParams} />
}

export function ProxmoxPage(_props: PluginPageProps) {
  const inRouter = useInRouterContext()
  return inRouter ? <ProxmoxPageWithRouter /> : <ProxmoxPageStandalone />
}

function ProxmoxPageInner({ searchParams }: { searchParams: URLSearchParams }) {
  const { locale } = useLocale()
  const copy = getProxmoxCopy(locale)

  const deepNode = searchParams.get("node")?.trim() ?? ""
  const deepVmidRaw = searchParams.get("vmid")?.trim() ?? ""
  const deepVmid = deepVmidRaw ? Number.parseInt(deepVmidRaw, 10) : Number.NaN
  const deepTab = searchParams.get("tab")?.trim() ?? ""

  const [overview, setOverview] = useState<ProxmoxOverviewResponse | null>(null)
  const [selectedNode, setSelectedNode] = useState("")
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  const [tab, setTab] = useState<ProxmoxTab>(() =>
    !deepVmidRaw && VALID_MAIN_TABS.has(deepTab as ProxmoxTab) ? (deepTab as ProxmoxTab) : "guests",
  )
  const [kindFilter, setKindFilter] = useState<"all" | GuestKind>("all")
  const [nodeTimeframe, setNodeTimeframe] = useState<RrdTimeframe>("hour")
  const [guestTimeframe, setGuestTimeframe] = useState<RrdTimeframe>("hour")

  const [guests, setGuests] = useState<ProxmoxGuest[]>([])
  const [storages, setStorages] = useState<ProxmoxStorageResponse | null>(null)
  const [nodeRrd, setNodeRrd] = useState<ProxmoxRrdResponse | null>(null)
  const [tasks, setTasks] = useState<ProxmoxTask[]>([])
  const [backups, setBackups] = useState<ProxmoxBackupsResponse | null>(null)
  const [disks, setDisks] = useState<ProxmoxDisksResponse | null>(null)
  const [syslog, setSyslog] = useState<ProxmoxSyslogResponse | null>(null)
  const [nodeLoading, setNodeLoading] = useState(false)
  const [nodeErrors, setNodeErrors] = useState<Partial<Record<NodeErrorKey, string>>>({})

  const [selectedTask, setSelectedTask] = useState<ProxmoxTask | null>(null)
  const [taskLog, setTaskLog] = useState<ProxmoxTaskLogResponse | null>(null)
  const [taskLogLoading, setTaskLogLoading] = useState(false)
  const [taskLogError, setTaskLogError] = useState<string | null>(null)

  const [guestSheet, setGuestSheet] = useState<GuestSheetState | null>(null)
  const [guestRrd, setGuestRrd] = useState<ProxmoxRrdResponse | null>(null)
  const [guestRrdError, setGuestRrdError] = useState<string | null>(null)
  const [guestSnapshots, setGuestSnapshots] = useState<ProxmoxSnapshotItem[]>([])
  const [guestSnapshotsLoading, setGuestSnapshotsLoading] = useState(false)
  const [guestSnapshotsError, setGuestSnapshotsError] = useState<string | null>(null)
  const [guestAgentInfo, setGuestAgentInfo] = useState<ProxmoxGuestAgentResponse | null>(null)
  const [guestAgentLoading, setGuestAgentLoading] = useState(false)
  const [guestAgentError, setGuestAgentError] = useState<string | null>(null)

  const [snapNameInput, setSnapNameInput] = useState("")
  const [snapDescInput, setSnapDescInput] = useState("")
  const [snapIncludeRam, setSnapIncludeRam] = useState(false)

  const [pendingAction, setPendingAction] = useState<PendingGuestAction | null>(null)
  const [actionExecuting, setActionExecuting] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)

  const nodeRequestIdRef = useRef(0)
  const nodeRrdRequestIdRef = useRef(0)
  const taskLogRequestIdRef = useRef(0)
  const guestRrdRequestIdRef = useRef(0)
  const guestSnapshotsRequestIdRef = useRef(0)
  const guestAgentRequestIdRef = useRef(0)
  const deepLinkedKeyRef = useRef<string | null>(null)
  const prevDeepNodeRef = useRef(deepNode)

  useEffect(() => {
    if (prevDeepNodeRef.current === deepNode) return
    prevDeepNodeRef.current = deepNode
    if (deepNode && overview?.nodes.some((n) => n.node === deepNode)) {
      setSelectedNode(deepNode)
    }
  }, [deepNode, overview?.nodes])

  const loadOverview = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const payload = await apiFetch<ProxmoxOverviewResponse>("/plugins/proxmox/overview")
      setOverview(payload)
      setSelectedNode((prev) => {
        if (prev && payload.nodes.some((n) => n.node === prev)) return prev
        if (deepNode && payload.nodes.some((n) => n.node === deepNode)) return deepNode
        return payload.nodes[0]?.node ?? ""
      })
    } catch (err) {
      setError(err instanceof Error ? err.message : copy.errorFallback)
    } finally {
      setLoading(false)
    }
  }, [copy.errorFallback, deepNode])

  const loadNodeRrd = useCallback(
    async (node: string, tf: RrdTimeframe) => {
      if (!node) return
      const reqId = ++nodeRrdRequestIdRef.current
      setNodeErrors((prev) => ({ ...prev, rrd: undefined }))
      try {
        const data = await apiFetch<ProxmoxRrdResponse>(
          `/plugins/proxmox/nodes/${encodeURIComponent(node)}/rrd?timeframe=${tf}`,
        )
        if (reqId !== nodeRrdRequestIdRef.current) return
        setNodeRrd(data)
      } catch (err) {
        if (reqId !== nodeRrdRequestIdRef.current) return
        setNodeErrors((prev) => ({
          ...prev,
          rrd: err instanceof Error ? err.message : copy.errorFallback,
        }))
      }
    },
    [copy.errorFallback],
  )

  const loadNodeDetails = useCallback(
    async (node: string) => {
      if (!node) return
      const reqId = ++nodeRequestIdRef.current
      setNodeLoading(true)
      setNodeErrors((prev) => ({
        rrd: prev.rrd,
      }))
      const enc = encodeURIComponent(node)
      const [guestsRes, storageRes, tasksRes, backupsRes, disksRes, syslogRes] =
        await Promise.allSettled([
          apiFetch<ProxmoxGuestsResponse>(`/plugins/proxmox/nodes/${enc}/guests`),
          apiFetch<ProxmoxStorageResponse>(`/plugins/proxmox/nodes/${enc}/storage`),
          apiFetch<ProxmoxTasksResponse>(`/plugins/proxmox/nodes/${enc}/tasks?limit=50`),
          apiFetch<ProxmoxBackupsResponse>(`/plugins/proxmox/nodes/${enc}/backups`),
          apiFetch<ProxmoxDisksResponse>(`/plugins/proxmox/nodes/${enc}/disks`),
          apiFetch<ProxmoxSyslogResponse>(`/plugins/proxmox/nodes/${enc}/syslog?limit=200`),
        ])
      if (reqId !== nodeRequestIdRef.current) return

      const nextErrors: Partial<Record<NodeErrorKey, string>> = {}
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
      if (tasksRes.status === "fulfilled") {
        setTasks(tasksRes.value.tasks)
      } else {
        setTasks([])
        nextErrors.tasks = tasksRes.reason instanceof Error ? tasksRes.reason.message : copy.errorFallback
      }
      if (backupsRes.status === "fulfilled") {
        setBackups(backupsRes.value)
      } else {
        setBackups(null)
        nextErrors.backups =
          backupsRes.reason instanceof Error ? backupsRes.reason.message : copy.errorFallback
      }
      if (disksRes.status === "fulfilled") {
        setDisks(disksRes.value)
      } else {
        setDisks(null)
        nextErrors.disks = disksRes.reason instanceof Error ? disksRes.reason.message : copy.errorFallback
      }
      if (syslogRes.status === "fulfilled") {
        setSyslog(syslogRes.value)
      } else {
        setSyslog(null)
        nextErrors.syslog = syslogRes.reason instanceof Error ? syslogRes.reason.message : copy.errorFallback
      }

      setNodeErrors((prev) => ({ ...nextErrors, ...(prev.rrd ? { rrd: prev.rrd } : {}) }))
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
    setGuestSnapshots([])
    setGuestSnapshotsError(null)
    setGuestAgentInfo(null)
    setGuestAgentError(null)
    setSelectedTask(null)
    setTaskLog(null)
    setTaskLogError(null)
    setNodeRrd(null)
  }, [selectedNode])

  useEffect(() => {
    if (overview?.configured && selectedNode) {
      void loadNodeDetails(selectedNode)
    }
  }, [loadNodeDetails, overview?.configured, selectedNode])

  useEffect(() => {
    if (overview?.configured && selectedNode) {
      void loadNodeRrd(selectedNode, nodeTimeframe)
    }
  }, [loadNodeRrd, nodeTimeframe, overview?.configured, selectedNode])

  const loadGuestRrd = useCallback(
    async (guest: ProxmoxGuest, tf: RrdTimeframe, reset = false) => {
      if (!selectedNode) return
      const reqId = ++guestRrdRequestIdRef.current
      if (reset) {
        setGuestRrd(null)
      }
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

  const loadGuestSnapshots = useCallback(
    async (guest: ProxmoxGuest) => {
      if (!selectedNode) return
      const reqId = ++guestSnapshotsRequestIdRef.current
      setGuestSnapshotsLoading(true)
      setGuestSnapshotsError(null)
      try {
        const data = await apiFetch<ProxmoxSnapshotsResponse>(
          `/plugins/proxmox/nodes/${encodeURIComponent(selectedNode)}/${guest.kind}/${guest.vmid}/snapshots`,
        )
        if (reqId !== guestSnapshotsRequestIdRef.current) return
        setGuestSnapshots(data.snapshots)
      } catch (err) {
        if (reqId !== guestSnapshotsRequestIdRef.current) return
        setGuestSnapshots([])
        setGuestSnapshotsError(err instanceof Error ? err.message : copy.errorFallback)
      } finally {
        if (reqId === guestSnapshotsRequestIdRef.current) {
          setGuestSnapshotsLoading(false)
        }
      }
    },
    [copy.errorFallback, selectedNode],
  )

  const loadGuestAgentInfo = useCallback(
    async (guest: ProxmoxGuest) => {
      if (!selectedNode || guest.kind !== "qemu") return
      const reqId = ++guestAgentRequestIdRef.current
      setGuestAgentLoading(true)
      setGuestAgentError(null)
      try {
        const data = await apiFetch<ProxmoxGuestAgentResponse>(
          `/plugins/proxmox/nodes/${encodeURIComponent(selectedNode)}/qemu/${guest.vmid}/agent-info`,
        )
        if (reqId !== guestAgentRequestIdRef.current) return
        setGuestAgentInfo(data)
      } catch (err) {
        if (reqId !== guestAgentRequestIdRef.current) return
        setGuestAgentInfo(null)
        setGuestAgentError(err instanceof Error ? err.message : copy.errorFallback)
      } finally {
        if (reqId === guestAgentRequestIdRef.current) {
          setGuestAgentLoading(false)
        }
      }
    },
    [copy.errorFallback, selectedNode],
  )

  const openGuestSheet = useCallback(
    (guest: ProxmoxGuest, sheetTab: GuestSheetTab) => {
      const canTerminal = guest.kind === "lxc" && guest.terminal_available && Boolean(selectedNode)
      const resolvedTab: GuestSheetTab = sheetTab === "terminal" && !canTerminal ? "overview" : sheetTab
      setGuestSheet({ guest, tab: resolvedTab })
      setGuestTimeframe(nodeTimeframe)
      setGuestSnapshots([])
      setGuestSnapshotsError(null)
      setGuestAgentInfo(null)
      setGuestAgentError(null)
      setSnapNameInput("")
      setSnapDescInput("")
      setSnapIncludeRam(false)
      void loadGuestRrd(guest, nodeTimeframe, true)
      void loadGuestSnapshots(guest)
      if (guest.kind === "qemu") {
        void loadGuestAgentInfo(guest)
      }
    },
    [loadGuestAgentInfo, loadGuestRrd, loadGuestSnapshots, nodeTimeframe, selectedNode],
  )

  useEffect(() => {
    if (!overview?.configured || !selectedNode || !Number.isFinite(deepVmid)) return
    const key = `${selectedNode}:${deepVmid}:${deepTab}`
    if (deepLinkedKeyRef.current === key) return
    const targetGuest = guests.find((g) => g.vmid === deepVmid)
    if (!targetGuest) return
    deepLinkedKeyRef.current = key
    const sheetTab: GuestSheetTab =
      deepTab === "snapshots" || deepTab === "terminal" ? deepTab : "overview"
    openGuestSheet(targetGuest, sheetTab)
  }, [deepTab, deepVmid, guests, openGuestSheet, overview?.configured, selectedNode])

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

  const inspectBackupJob = useCallback(
    (job: ProxmoxBackupJobItem) => {
      void inspectTask({
        upid: job.upid,
        type: "vzdump",
        status: job.status,
        state: job.state,
        user: "",
        starttime: job.starttime,
        endtime: job.endtime,
        vmid: job.vmid,
      })
    },
    [inspectTask],
  )

  const previewGuestAction = useCallback(
    async (guest: ProxmoxGuest, action: GuestAction, options?: PreviewActionOptions) => {
      if (!selectedNode) return
      setActionError(null)
      setError(null)
      const body: Record<string, unknown> = { action }
      if (options?.snapname) body.snapname = options.snapname
      if (options?.description) body.description = options.description
      if (options?.include_ram) body.include_ram = true
      try {
        const preview = await apiFetch<ActionPreviewResponse>(
          `/plugins/proxmox/nodes/${encodeURIComponent(selectedNode)}/${guest.kind}/${guest.vmid}/actions/preview`,
          { method: "POST", body },
        )
        setPendingAction({ guest, action, preview, snapname: options?.snapname })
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
      const completedAction = pendingAction.action
      const targetGuest = pendingAction.guest
      setPendingAction(null)
      setNotice(`${result.message} (${copy.auditRecorded}: ${result.audit_id})`)
      if (completedAction === "create_snapshot") {
        setSnapNameInput("")
        setSnapDescInput("")
        setSnapIncludeRam(false)
      }
      const refreshes: Array<Promise<unknown>> = [
        loadOverview(),
        loadNodeDetails(selectedNode),
        loadNodeRrd(selectedNode, nodeTimeframe),
      ]
      if (
        completedAction === "create_snapshot" ||
        completedAction === "rollback_snapshot" ||
        completedAction === "delete_snapshot"
      ) {
        refreshes.push(loadGuestSnapshots(targetGuest))
      }
      await Promise.all(refreshes)
    } catch (err) {
      setPendingAction(null)
      setActionError(null)
      setError(err instanceof Error ? err.message : copy.errorFallback)
    } finally {
      setActionExecuting(false)
    }
  }, [
    copy.auditRecorded,
    copy.errorFallback,
    loadGuestSnapshots,
    loadNodeDetails,
    loadNodeRrd,
    loadOverview,
    nodeTimeframe,
    pendingAction,
    selectedNode,
  ])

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
      if (act === "create_snapshot") return copy.actionCreateSnapshot
      if (act === "rollback_snapshot") return copy.actionRollbackSnapshot
      if (act === "delete_snapshot") return copy.actionDeleteSnapshot
      return act
    },
    [
      copy.actionCreateSnapshot,
      copy.actionDeleteSnapshot,
      copy.actionReboot,
      copy.actionRollbackSnapshot,
      copy.actionShutdown,
      copy.actionStart,
      copy.actionStop,
    ],
  )

  const guestColumns = useMemo<DataTableColumn<ProxmoxGuest>[]>(
    () => [
      {
        id: "vmid",
        header: copy.colGuestId,
        accessor: (row) => row.vmid,
        sortValue: (row) => row.vmid,
        nowrap: true,
        numeric: true,
        cell: (row) => (
          <span className="inline-flex items-center gap-1">
            <Badge tone="neutral">{row.kind.toUpperCase()}</Badge>
            <span className="font-mono text-xs font-semibold tabular-nums text-ink">{row.vmid}</span>
          </span>
        ),
      },
      {
        id: "name",
        header: copy.colName,
        accessor: (row) => `${row.name} ${row.tags.join(" ")}`,
        truncate: true,
        className: "max-w-[7.5rem] sm:max-w-[14rem]",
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
        id: "ip",
        header: copy.colGuestIp,
        accessor: (row) => `${row.primary_ip ?? ""} ${(row.ip_addresses ?? []).join(" ")}`.trim(),
        nowrap: true,
        hideBelow: "sm",
        cell: (row) => (
          <span
            className={`font-mono text-xs tabular-nums ${row.primary_ip ? "text-ink" : "text-muted"}`}
            title={(row.ip_addresses ?? []).length > 0 ? row.ip_addresses?.join(", ") : undefined}
          >
            {row.primary_ip || "—"}
          </span>
        ),
      },
      {
        id: "cpu",
        header: copy.colCpu,
        accessor: (row) => row.cpu_ratio,
        numeric: true,
        align: "right",
        nowrap: true,
        hideBelow: "md",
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
        hideBelow: "sm",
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
            {
              id: "snapshots",
              label: copy.openSnapshots,
              icon: <Camera className="h-3.5 w-3.5" aria-hidden="true" />,
              onClick: () => openGuestSheet(row, "snapshots"),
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
        accessor: (row) => `${row.type} ${formatTaskType(row.type, locale)}`,
        nowrap: true,
        cell: (row) => (
          <span className="font-mono text-xs font-semibold text-ink">
            {formatTaskType(row.type, locale)}
          </span>
        ),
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
          <TaskStatusBadge
            status={row.status}
            ok={row.status.trim().toUpperCase() === "OK"}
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
    [copy, locale],
  )

  const syslogLines = useMemo<StaticLogEntry[]>(() => {
    return (syslog?.lines ?? []).map((line) => ({
      id: `sys-${line.n}`,
      message: line.t,
    }))
  }, [syslog])

  const taskLogLines = useMemo<StaticLogEntry[]>(() => {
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
        details: pendingAction.snapname
          ? [{ label: copy.snapshotNameLabel, value: pendingAction.snapname }]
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
                if (selectedNode) {
                  void loadNodeDetails(selectedNode)
                  void loadNodeRrd(selectedNode, nodeTimeframe)
                }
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
            <TimeframePills value={nodeTimeframe} onChange={setNodeTimeframe} copy={copy} />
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

      <div className="flex flex-wrap items-center gap-1 border-b border-line" role="tablist">
        {(
          [
            { id: "guests", label: copy.tabGuests, icon: Server, badge: null },
            { id: "tasks", label: copy.tabTasks, icon: ListChecks, badge: null },
            {
              id: "backups",
              label: copy.tabBackups,
              icon: Archive,
              badge: backups?.stale || (backups?.failed_recent ?? 0) > 0 ? "warning" : null,
            },
            {
              id: "disks",
              label: copy.tabDisks,
              icon: Disc,
              badge: disks?.has_warnings ? "warning" : null,
            },
            { id: "syslog", label: copy.tabSyslog, icon: ScrollText, badge: null },
          ] as const
        ).map(({ id, label, icon: Icon, badge }) => (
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
            {badge ? (
              <span className="h-1.5 w-1.5 rounded-full bg-warning" aria-hidden="true" />
            ) : null}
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

      {tab === "backups" ? (
        <BackupsTabPanel
          backups={backups}
          loading={nodeLoading}
          error={nodeErrors.backups}
          locale={locale}
          copy={copy}
          onInspectJob={inspectBackupJob}
        />
      ) : null}

      {tab === "disks" ? (
        <DisksTabPanel
          disks={disks}
          loading={nodeLoading}
          error={nodeErrors.disks}
          locale={locale}
          copy={copy}
        />
      ) : null}

      {tab === "syslog" ? (
        <StaticLogViewer
          key={selectedNode}
          title={`${copy.syslogTitle} · ${selectedNode}`}
          lines={syslogLines}
          loading={nodeLoading}
          error={nodeErrors.syslog ?? null}
          emptyMessage={copy.syslogEmpty}
          downloadFileName={`${selectedNode}-syslog.log`}
          copy={copy}
          data-testid="log-viewer"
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
                <button
                  type="button"
                  role="tab"
                  aria-selected={guestSheet.tab === "snapshots"}
                  onClick={() => setGuestSheet((prev) => (prev ? { ...prev, tab: "snapshots" } : prev))}
                  className={`-mb-px inline-flex items-center gap-1.5 border-b-2 px-3 py-2 text-xs font-medium transition-colors ${
                    guestSheet.tab === "snapshots"
                      ? "border-accent text-ink"
                      : "border-transparent text-muted hover:text-ink"
                  }`}
                >
                  <Camera className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{copy.sheetTabSnapshots}</span>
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
                    value={guestTimeframe}
                    onChange={(nextTf) => {
                      setGuestTimeframe(nextTf)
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
                  columns={2}
                />
                {guestSheet.guest.kind === "qemu" ? (
                  <GuestAgentSection
                    agentInfo={guestAgentInfo}
                    loading={guestAgentLoading}
                    error={guestAgentError}
                    copy={copy}
                  />
                ) : null}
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
            ) : guestSheet.tab === "snapshots" ? (
              <GuestSnapshotsSection
                guest={guestSheet.guest}
                snapshots={guestSnapshots}
                loading={guestSnapshotsLoading}
                error={guestSnapshotsError}
                canMutate={!overview?.read_only && guestSheet.guest.allowed_actions.length > 0}
                snapName={snapNameInput}
                onSnapNameChange={setSnapNameInput}
                snapDesc={snapDescInput}
                onSnapDescChange={setSnapDescInput}
                includeRam={snapIncludeRam}
                onIncludeRamChange={setSnapIncludeRam}
                onCreateSnapshot={() =>
                  void previewGuestAction(guestSheet.guest, "create_snapshot", {
                    snapname: snapNameInput.trim(),
                    description: snapDescInput.trim() || undefined,
                    include_ram: snapIncludeRam,
                  })
                }
                onRollbackSnapshot={(snapname) =>
                  void previewGuestAction(guestSheet.guest, "rollback_snapshot", { snapname })
                }
                onDeleteSnapshot={(snapname) =>
                  void previewGuestAction(guestSheet.guest, "delete_snapshot", { snapname })
                }
                copy={copy}
              />
            ) : (
              <div data-testid="proxmox-lxc-terminal-panel" className="space-y-2">
                <p className="text-xs text-muted">{copy.terminalBlankHint}</p>
                <TerminalPane
                  title={`${selectedNode} · CT ${guestSheet.guest.vmid}`}
                  connection={terminalConnection}
                  className="h-[calc(100vh-13rem)] min-h-[480px]"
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
        title={
          selectedTask
            ? `${copy.taskLogTitle}: ${formatTaskType(selectedTask.type, locale)}`
            : copy.taskLogTitle
        }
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
          <div data-rf-plugin="proxmox" className="space-y-3">
            {(() => {
              const failureDetail =
                taskLog?.exitstatus && taskLog.exitstatus.trim().toUpperCase() !== "OK"
                  ? taskLog.exitstatus
                  : selectedTask.status && selectedTask.status.trim().toUpperCase() !== "OK"
                    ? selectedTask.status
                    : null
              return selectedTask.state !== "running" && failureDetail ? (
                <div className="rounded-md border border-danger/25 bg-danger-soft px-3 py-2 text-xs text-danger-ink break-words">
                  <span className="font-semibold">{copy.taskStatusSummary}: </span>
                  <span className="font-mono">{failureDetail}</span>
                </div>
              ) : null
            })()}
            <StaticLogViewer
              key={selectedTask.upid}
              title={
                taskLog
                  ? `${formatTaskState(taskLog.state, locale)} · ${formatTaskExitStatus(taskLog.exitstatus, locale)}`
                  : copy.taskLogLoading
              }
              lines={taskLogLines}
              loading={taskLogLoading}
              error={taskLogError}
              downloadFileName={`pve-task-${selectedTask.type}.log`}
              copy={copy}
              data-testid="proxmox-task-log-viewer"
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
