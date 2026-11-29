import {
  Badge,
  Button,
  ConfirmActionDialog,
  DataTable,
  PageHeader,
  PluginLink,
  RelativeTime,
  RowActions,
  StatGrid,
  StatTile,
  StatePanel,
  Status,
  TargetSwitcher,
  apiFetch,
  useLocale,
  type ConfirmActionRequest,
  type DataTableColumn,
  type PluginPageProps,
  type RowActionMenuEntry,
} from "@reliaforge/plugin-sdk"
import {
  Activity,
  Boxes,
  ExternalLink,
  FileCode2,
  GitBranch,
  Network,
  Play,
  RefreshCw,
  RotateCw,
  Scale,
  ScrollText,
  Search,
  Server,
  ShieldAlert,
  ShieldCheck,
  ShieldOff,
  Stethoscope,
  Terminal,
  Trash2,
  X,
} from "lucide-react"
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { useInRouterContext, useSearchParams } from "react-router-dom"
import {
  EventDetailSheet,
  ManifestSheet,
  PodInspectSheet,
  ScaleSheet,
  WorkloadLogsSheet,
  type PodInspectTab,
} from "./PodInspectPanels"
import { getK8sCopy } from "./i18n"
import type {
  ActionExecuteResponse,
  ActionPreviewResponse,
  K8sCertificate,
  K8sEvent,
  K8sEventsResponse,
  K8sHttpRoute,
  K8sManifestResponse,
  K8sNamespace,
  K8sNamespacesResponse,
  K8sNetworkResponse,
  K8sNode,
  K8sNodeDetail,
  K8sNodesResponse,
  K8sPod,
  K8sPodsResponse,
  K8sPvc,
  K8sService,
  K8sStorageResponse,
  K8sSummaryResponse,
  K8sTarget,
  K8sTargetsResponse,
  K8sWorkload,
  K8sWorkloadsResponse,
} from "./types"
import {
  barToneClass,
  formatBytesCompact,
  formatGiB,
  isDangerWaitingReason,
  ratioPct,
  terminationBadgeTone,
  withTarget,
} from "./urlHelpers"

type K8sTab = "workloads" | "pods" | "nodes" | "network" | "events"
type NetStorageSubTab = "services" | "routes_tls" | "pvcs"

const LOGGABLE_WORKLOAD_KINDS = new Set(["Deployment", "StatefulSet", "DaemonSet", "Job"])

interface ParsedK8sQuery {
  tab: K8sTab
  netSubTab: NetStorageSubTab
  netSubTabExplicit: boolean
  ns: string
  q: string
  pod: string
  eventType: "" | "Warning" | "Normal"
}

function parseK8sQueryState(params: URLSearchParams): ParsedK8sQuery {
  const rawTab = (params.get("tab") ?? "").trim().toLowerCase()
  const rawSub = (params.get("subtab") ?? "").trim().toLowerCase()
  const pod = (params.get("pod") ?? "").trim()
  const ns = (params.get("ns") ?? params.get("namespace") ?? "").trim()
  const q = params.get("q") ?? ""
  const rawType = (params.get("type") ?? "").trim()
  const eventType: "" | "Warning" | "Normal" =
    rawType === "Warning" || rawType === "Normal" ? rawType : ""

  let tab: K8sTab = "workloads"
  let netSubTab: NetStorageSubTab = "services"
  let netSubTabExplicit = false

  if (rawTab === "workloads" || rawTab === "pods" || rawTab === "nodes" || rawTab === "network" || rawTab === "events") {
    tab = rawTab
  } else if (rawTab === "storage" || rawTab === "pvcs" || rawTab === "pvc") {
    tab = "network"
    netSubTab = "pvcs"
    netSubTabExplicit = true
  } else if (rawTab === "routes" || rawTab === "httproutes" || rawTab === "tls" || rawTab === "certs") {
    tab = "network"
    netSubTab = "routes_tls"
    netSubTabExplicit = true
  } else if (rawTab === "services") {
    tab = "network"
    netSubTab = "services"
    netSubTabExplicit = true
  } else if (!rawTab && pod) {
    tab = "pods"
  }

  if (rawSub === "pvcs" || rawSub === "pvc") {
    netSubTab = "pvcs"
    netSubTabExplicit = true
  } else if (rawSub === "routes_tls" || rawSub === "routes" || rawSub === "httproutes" || rawSub === "tls") {
    netSubTab = "routes_tls"
    netSubTabExplicit = true
  } else if (rawSub === "services") {
    netSubTab = "services"
    netSubTabExplicit = true
  }

  return { tab, netSubTab, netSubTabExplicit, ns, q, pod, eventType }
}

function workloadSeverityRank(w: K8sWorkload): number {
  if (w.status === "degraded") return 0
  if (w.status === "progressing") return 1
  return 2
}

function isPodReadyComplete(ready: string): boolean {
  const [rStr, tStr] = ready.split("/")
  const r = Number(rStr)
  const t = Number(tStr)
  return Number.isFinite(r) && Number.isFinite(t) && t > 0 && r >= t
}

function isPodUnhealthy(p: K8sPod): boolean {
  if (p.phase === "Failed" || p.phase === "Unknown" || p.phase === "Pending") return true
  if (p.waiting_reason) return true
  return p.phase === "Running" && !isPodReadyComplete(p.ready)
}

function podSeverityRank(p: K8sPod): number {
  if (p.phase === "Failed" || p.phase === "Unknown") return 0
  if (isDangerWaitingReason(p.waiting_reason)) return 0
  if (p.phase === "Pending" || Boolean(p.waiting_reason)) return 1
  if (p.phase === "Running" && !isPodReadyComplete(p.ready)) return 1
  if (p.phase === "Running") return 2
  if (p.phase === "Succeeded") return 3
  return 2
}

function localizedPvcPhase(phase: string, copy: ReturnType<typeof getK8sCopy>): { status: string; label: string } {
  if (phase === "Bound") return { status: "healthy", label: copy.pvcBound }
  if (phase === "Pending") return { status: "warning", label: copy.pvcPending }
  if (phase === "Lost") return { status: "error", label: copy.pvcLost }
  return { status: "warning", label: phase }
}

function TableSearchInput({
  value,
  onChange,
  placeholder,
  clearLabel,
}: {
  value: string
  onChange: (next: string) => void
  placeholder: string
  clearLabel: string
}) {
  return (
    <div className="flex min-w-[12rem] max-w-xs flex-1 items-center gap-1.5 rounded-md border border-line bg-panel px-2.5 py-1">
      <Search className="h-3.5 w-3.5 shrink-0 text-muted" aria-hidden="true" />
      <input
        type="search"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder={placeholder}
        aria-label={placeholder}
        className="w-full bg-transparent text-xs text-ink placeholder:text-muted focus:outline-none"
      />
      {value ? (
        <button
          type="button"
          onClick={() => onChange("")}
          aria-label={clearLabel}
          className="inline-flex h-5 w-5 items-center justify-center rounded text-muted hover:bg-neutral-soft hover:text-ink"
        >
          <X className="h-3 w-3" aria-hidden="true" />
        </button>
      ) : null}
    </div>
  )
}

function FilterTogglePill({
  label,
  count,
  active,
  onClick,
}: {
  label: string
  count: number
  active: boolean
  onClick: () => void
}) {
  return (
    <button
      type="button"
      aria-pressed={active}
      onClick={onClick}
      className={`inline-flex h-7 items-center gap-1.5 rounded-md border px-2.5 text-xs font-medium transition-colors ${
        active
          ? "border-accent/40 bg-accent-soft text-accent"
          : "border-line bg-panel text-muted hover:text-ink"
      }`}
    >
      <span>{label}</span>
      <span className="font-mono text-[11px] tabular-nums opacity-80">{count}</span>
    </button>
  )
}

function NodeBars({
  node,
  copy,
}: {
  node: K8sNode
  copy: ReturnType<typeof getK8sCopy>
}) {
  const cpuPct = ratioPct(node.cpu_usage_cores, node.cpu_capacity_cores)
  const memPct = ratioPct(node.mem_usage_bytes, node.mem_capacity_bytes)

  return (
    <div className="space-y-1 text-[11px] tabular-nums text-muted">
      <div className="flex items-center gap-2">
        <span className="w-8 shrink-0">{copy.nodeCpu}</span>
        <span className="h-1.5 flex-1 overflow-hidden rounded-sm bg-neutral-soft">
          <span className={`block h-full ${barToneClass(cpuPct)}`} style={{ width: `${cpuPct ?? 0}%` }} />
        </span>
        <span className="shrink-0 font-mono text-ink">
          {node.cpu_usage_cores !== null && cpuPct !== null
            ? `${node.cpu_usage_cores.toFixed(1)}/${node.cpu_capacity_cores.toFixed(0)}c (${cpuPct.toFixed(0)}%)`
            : `${copy.noMetrics} / ${node.cpu_capacity_cores.toFixed(0)}c`}
        </span>
      </div>
      <div className="flex items-center gap-2">
        <span className="w-8 shrink-0">{copy.nodeMem}</span>
        <span className="h-1.5 flex-1 overflow-hidden rounded-sm bg-neutral-soft">
          <span className={`block h-full ${barToneClass(memPct)}`} style={{ width: `${memPct ?? 0}%` }} />
        </span>
        <span className="shrink-0 font-mono text-ink">
          {node.mem_usage_bytes !== null && memPct !== null
            ? `${formatGiB(node.mem_usage_bytes)}/${formatGiB(node.mem_capacity_bytes)} (${memPct.toFixed(0)}%)`
            : `${copy.noMetrics} / ${formatGiB(node.mem_capacity_bytes)}`}
        </span>
      </div>
    </div>
  )
}

interface PendingK8sAction {
  preview: ActionPreviewResponse
  argocdWarning?: string
}

export function KubernetesPage(props: PluginPageProps) {
  const inRouter = useInRouterContext()
  if (inRouter) {
    return <KubernetesPageWithRouter {...props} />
  }
  return <KubernetesPageFallback {...props} />
}

function KubernetesPageWithRouter(props: PluginPageProps) {
  const [searchParams, setSearchParams] = useSearchParams()
  return (
    <KubernetesPageContent
      {...props}
      searchParams={searchParams}
      setSearchParams={setSearchParams}
    />
  )
}

function KubernetesPageFallback(props: PluginPageProps) {
  const [searchParams, setSearchParams] = useState(
    () => new URLSearchParams(typeof window !== "undefined" ? window.location.search : ""),
  )
  const updateParams = useCallback(
    (next: URLSearchParams) => {
      setSearchParams(new URLSearchParams(next))
    },
    [],
  )
  return (
    <KubernetesPageContent
      {...props}
      searchParams={searchParams}
      setSearchParams={updateParams}
    />
  )
}

function KubernetesPageContent({
  searchParams,
  setSearchParams,
}: PluginPageProps & {
  searchParams: URLSearchParams
  setSearchParams: (next: URLSearchParams, options?: { replace?: boolean }) => void
}) {
  const { locale } = useLocale()
  const copy = getK8sCopy(locale)
  const initialQuery = useMemo(() => parseK8sQueryState(searchParams), []) // eslint-disable-line react-hooks/exhaustive-deps

  const [targets, setTargets] = useState<K8sTarget[]>([])
  const [selectedTarget, setSelectedTarget] = useState("")
  const [summary, setSummary] = useState<K8sSummaryResponse | null>(null)
  const [namespaces, setNamespaces] = useState<K8sNamespace[]>([])
  const [selectedNs, setSelectedNs] = useState(initialQuery.ns)
  const [tab, setTab] = useState<K8sTab>(initialQuery.tab)
  const [netSubTab, setNetSubTab] = useState<NetStorageSubTab>(initialQuery.netSubTab)
  const [kindFilter, setKindFilter] = useState("")
  const [eventTypeFilter, setEventTypeFilter] = useState<"" | "Warning" | "Normal">(initialQuery.eventType)
  const [searchQuery, setSearchQuery] = useState(initialQuery.q)
  const [certSearchQuery, setCertSearchQuery] = useState(initialQuery.q)
  const [workloadsUnhealthyOnly, setWorkloadsUnhealthyOnly] = useState(false)
  const [workloadsHideCompletedJobs, setWorkloadsHideCompletedJobs] = useState(false)
  const [podsUnhealthyOnly, setPodsUnhealthyOnly] = useState(false)
  const [podsHideCompletedJobs, setPodsHideCompletedJobs] = useState(false)

  const [workloads, setWorkloads] = useState<K8sWorkload[]>([])
  const [pods, setPods] = useState<K8sPod[]>([])
  const [nodeDetails, setNodeDetails] = useState<K8sNodeDetail[]>([])
  const [network, setNetwork] = useState<K8sNetworkResponse | null>(null)
  const [pvcs, setPvcs] = useState<K8sPvc[]>([])
  const [events, setEvents] = useState<K8sEvent[]>([])

  const [loading, setLoading] = useState(true)
  const [tabLoading, setTabLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  const [manifestOpen, setManifestOpen] = useState(false)
  const [manifestData, setManifestData] = useState<K8sManifestResponse | null>(null)
  const [manifestLoading, setManifestLoading] = useState(false)
  const [manifestError, setManifestError] = useState<string | null>(null)

  const [podInspect, setPodInspect] = useState<{ pod: K8sPod; tab: PodInspectTab } | null>(null)
  const [workloadLogsTarget, setWorkloadLogsTarget] = useState<K8sWorkload | null>(null)
  const [scaleTarget, setScaleTarget] = useState<K8sWorkload | null>(null)
  const [selectedEvent, setSelectedEvent] = useState<K8sEvent | null>(null)

  const [pendingAction, setPendingAction] = useState<PendingK8sAction | null>(null)
  const [actionExecuting, setActionExecuting] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)
  const tabRequestIdRef = useRef(0)
  const lastWrittenSearchRef = useRef<string | null>(null)
  const manualSubTabRef = useRef(initialQuery.netSubTabExplicit)
  const autoOpenedPodRef = useRef("")
  const pendingPodParam = (searchParams.get("pod") ?? "").trim()
  const searchParamsKey = searchParams.toString()

  useEffect(() => {
    if (lastWrittenSearchRef.current !== null && searchParamsKey === lastWrittenSearchRef.current) {
      return
    }
    const parsed = parseK8sQueryState(new URLSearchParams(searchParamsKey))
    setTab(parsed.tab)
    setSelectedNs(parsed.ns)
    setSearchQuery(parsed.q)
    setCertSearchQuery(parsed.q)
    setEventTypeFilter(parsed.eventType)
    if (parsed.netSubTabExplicit) {
      setNetSubTab(parsed.netSubTab)
      manualSubTabRef.current = true
    }
    autoOpenedPodRef.current = ""
  }, [searchParamsKey])

  const updateUrlParams = useCallback(
    (overrides: {
      tab?: K8sTab
      ns?: string
      q?: string
      eventType?: "" | "Warning" | "Normal"
      netSubTab?: NetStorageSubTab
      clearPod?: boolean
    }) => {
      const next = new URLSearchParams(searchParamsKey)
      next.delete("namespace")
      const nextTab = overrides.tab ?? tab
      const nextNs = overrides.ns ?? selectedNs
      const nextQ = overrides.q ?? searchQuery
      const nextEventType = overrides.eventType ?? eventTypeFilter
      const nextSubTab = overrides.netSubTab ?? netSubTab

      if (nextTab === "workloads") next.delete("tab")
      else next.set("tab", nextTab)

      if (nextNs) next.set("ns", nextNs)
      else next.delete("ns")

      if (nextQ) next.set("q", nextQ)
      else next.delete("q")

      if (nextTab === "events" && nextEventType) next.set("type", nextEventType)
      else next.delete("type")

      if (nextTab === "network" && nextSubTab !== "services") next.set("subtab", nextSubTab)
      else next.delete("subtab")

      if (overrides.clearPod) {
        next.delete("pod")
      }

      const nextStr = next.toString()
      if (nextStr !== searchParamsKey) {
        lastWrittenSearchRef.current = nextStr
        setSearchParams(next, { replace: true })
      }
    },
    [eventTypeFilter, netSubTab, searchParamsKey, searchQuery, selectedNs, setSearchParams, tab],
  )

  const handleTabSelect = useCallback(
    (nextTab: K8sTab) => {
      setTab(nextTab)
      updateUrlParams({ tab: nextTab })
    },
    [updateUrlParams],
  )

  const handleNsChange = useCallback(
    (nextNs: string) => {
      setSelectedNs(nextNs)
      updateUrlParams({ ns: nextNs })
    },
    [updateUrlParams],
  )

  const handleSearchChange = useCallback(
    (nextQ: string) => {
      setSearchQuery(nextQ)
      updateUrlParams({ q: nextQ })
    },
    [updateUrlParams],
  )

  const handleEventTypeChange = useCallback(
    (nextType: "" | "Warning" | "Normal") => {
      setEventTypeFilter(nextType)
      updateUrlParams({ eventType: nextType })
    },
    [updateUrlParams],
  )

  const handleNetSubTabSelect = useCallback(
    (nextSub: NetStorageSubTab) => {
      manualSubTabRef.current = true
      setNetSubTab(nextSub)
      updateUrlParams({ tab: "network", netSubTab: nextSub })
    },
    [updateUrlParams],
  )

  const activeTarget = targets.length > 1 ? selectedTarget : ""

  const loadClusterHeader = useCallback(async (explicitTarget?: string) => {
    setLoading(true)
    setError(null)
    try {
      const targetRes = await apiFetch<K8sTargetsResponse>("/plugins/kubernetes/targets")
      setTargets(targetRes.targets)
      let effectiveTarget = ""
      if (targetRes.targets.length > 1) {
        const candidate = explicitTarget ?? selectedTarget
        const valid = candidate && targetRes.targets.some((t) => t.id === candidate)
        effectiveTarget = valid
          ? candidate
          : targetRes.default_target ?? targetRes.targets[0]?.id ?? ""
        if (effectiveTarget !== selectedTarget) {
          setSelectedTarget(effectiveTarget)
        }
      } else if (selectedTarget) {
        setSelectedTarget("")
      }

      const sumRes = await apiFetch<K8sSummaryResponse>(
        withTarget("/plugins/kubernetes/summary", effectiveTarget),
      )
      setSummary(sumRes)
      if (sumRes.configured) {
        const nsRes = await apiFetch<K8sNamespacesResponse>(
          withTarget("/plugins/kubernetes/namespaces", effectiveTarget),
        )
        setNamespaces(nsRes.namespaces)
      } else {
        setNamespaces([])
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : copy.errorFallback)
    } finally {
      setLoading(false)
    }
  }, [copy.errorFallback, selectedTarget])

  const loadTabData = useCallback(async () => {
    if (!summary?.configured) return
    const reqId = ++tabRequestIdRef.current
    setTabLoading(true)
    try {
      const nsParam = selectedNs ? `namespace=${encodeURIComponent(selectedNs)}` : ""
      if (tab === "workloads") {
        const params = new URLSearchParams()
        if (selectedNs) params.set("namespace", selectedNs)
        if (kindFilter) params.set("kind", kindFilter)
        const qs = params.toString()
        const res = await apiFetch<K8sWorkloadsResponse>(
          withTarget(`/plugins/kubernetes/workloads${qs ? `?${qs}` : ""}`, activeTarget),
        )
        if (reqId !== tabRequestIdRef.current) return
        setWorkloads(res.workloads)
      } else if (tab === "pods") {
        const res = await apiFetch<K8sPodsResponse>(
          withTarget(`/plugins/kubernetes/pods${nsParam ? `?${nsParam}` : ""}`, activeTarget),
        )
        if (reqId !== tabRequestIdRef.current) return
        setPods(res.pods)
      } else if (tab === "nodes") {
        const res = await apiFetch<K8sNodesResponse>(
          withTarget("/plugins/kubernetes/nodes", activeTarget),
        )
        if (reqId !== tabRequestIdRef.current) return
        setNodeDetails(res.nodes)
      } else if (tab === "network") {
        const [netRes, stRes] = await Promise.all([
          apiFetch<K8sNetworkResponse>(
            withTarget(`/plugins/kubernetes/network${nsParam ? `?${nsParam}` : ""}`, activeTarget),
          ),
          apiFetch<K8sStorageResponse>(
            withTarget(`/plugins/kubernetes/storage${nsParam ? `?${nsParam}` : ""}`, activeTarget),
          ),
        ])
        if (reqId !== tabRequestIdRef.current) return
        setNetwork(netRes)
        setPvcs(stRes.pvcs)
      } else {
        const params = new URLSearchParams()
        if (selectedNs) params.set("namespace", selectedNs)
        if (eventTypeFilter) params.set("type", eventTypeFilter)
        params.set("limit", "100")
        const res = await apiFetch<K8sEventsResponse>(
          withTarget(`/plugins/kubernetes/events?${params.toString()}`, activeTarget),
        )
        if (reqId !== tabRequestIdRef.current) return
        setEvents(res.events)
      }
    } catch (err) {
      if (reqId !== tabRequestIdRef.current) return
      setError(err instanceof Error ? err.message : copy.errorFallback)
    } finally {
      if (reqId === tabRequestIdRef.current) {
        setTabLoading(false)
      }
    }
  }, [activeTarget, copy.errorFallback, eventTypeFilter, kindFilter, selectedNs, summary?.configured, tab])

  useEffect(() => {
    void loadClusterHeader()
  }, [loadClusterHeader])

  useEffect(() => {
    void loadTabData()
  }, [loadTabData])

  useEffect(() => {
    if (tab !== "pods" || tabLoading || !pendingPodParam || pods.length === 0) return
    const key = `${selectedNs}:${pendingPodParam}`
    if (autoOpenedPodRef.current === key) return
    const matched =
      pods.find((p) => p.name === pendingPodParam && (!selectedNs || p.namespace === selectedNs))
      ?? pods.find((p) => p.name === pendingPodParam)
    if (matched) {
      autoOpenedPodRef.current = key
      setPodInspect({ pod: matched, tab: "logs" })
    }
  }, [pendingPodParam, pods, selectedNs, tab, tabLoading])

  useEffect(() => {
    if (tab !== "network" || tabLoading || manualSubTabRef.current || !network) return
    const trimmed = searchQuery.trim().toLowerCase()
    if (!trimmed) return
    const svcMatch = network.services.some(
      (s) => s.name.toLowerCase().includes(trimmed) || s.namespace.toLowerCase().includes(trimmed),
    )
    if (svcMatch) return
    const routeOrCertMatch =
      network.http_routes.some(
        (r) =>
          r.name.toLowerCase().includes(trimmed)
          || r.namespace.toLowerCase().includes(trimmed)
          || r.hostnames.some((h) => h.toLowerCase().includes(trimmed)),
      )
      || network.certificates.some(
        (c) => c.name.toLowerCase().includes(trimmed) || c.namespace.toLowerCase().includes(trimmed),
      )
    if (routeOrCertMatch) {
      setNetSubTab("routes_tls")
      return
    }
    const pvcMatch = pvcs.some(
      (p) => p.name.toLowerCase().includes(trimmed) || p.namespace.toLowerCase().includes(trimmed),
    )
    if (pvcMatch) {
      setNetSubTab("pvcs")
    }
  }, [network, pvcs, searchQuery, tab, tabLoading])

  const handleTargetChange = useCallback(
    (nextTargetId: string) => {
      if (nextTargetId === selectedTarget) return
      setSelectedTarget(nextTargetId)
      setSelectedNs("")
      setPodInspect(null)
      setWorkloadLogsTarget(null)
      setManifestOpen(false)
      setScaleTarget(null)
      setPendingAction(null)
      void loadClusterHeader(nextTargetId)
    },
    [loadClusterHeader, selectedTarget],
  )

  const openManifest = useCallback(
    async (workload: K8sWorkload) => {
      setManifestOpen(true)
      setManifestData(null)
      setManifestLoading(true)
      setManifestError(null)
      try {
        const res = await apiFetch<K8sManifestResponse>(
          withTarget(
            `/plugins/kubernetes/resources/${encodeURIComponent(workload.kind)}/${encodeURIComponent(workload.namespace)}/${encodeURIComponent(workload.name)}/manifest`,
            activeTarget,
          ),
        )
        setManifestData(res)
      } catch (err) {
        setManifestError(err instanceof Error ? err.message : copy.errorFallback)
      } finally {
        setManifestLoading(false)
      }
    },
    [activeTarget, copy.errorFallback],
  )

  const previewAction = useCallback(
    async (
      body: { action: string; namespace: string; kind: string; name: string; replicas?: number },
      gitopsApp?: string | null,
    ) => {
      setActionError(null)
      setError(null)
      try {
        const preview = await apiFetch<ActionPreviewResponse>(
          withTarget("/plugins/kubernetes/actions/preview", activeTarget),
          {
            method: "POST",
            body,
          },
        )
        const argocdWarning = gitopsApp
          ? copy.argocdWarning.replace("{app}", gitopsApp)
          : undefined
        setPendingAction({ preview, argocdWarning })
      } catch (err) {
        setError(err instanceof Error ? err.message : copy.errorFallback)
      }
    },
    [activeTarget, copy.argocdWarning, copy.errorFallback],
  )

  const confirmAction = useCallback(async () => {
    if (!pendingAction) return
    setActionExecuting(true)
    setActionError(null)
    try {
      const result = await apiFetch<ActionExecuteResponse>(
        withTarget("/plugins/kubernetes/actions/execute", activeTarget),
        {
          method: "POST",
          body: { token: pendingAction.preview.token },
        },
      )
      if (result.status !== "succeeded") {
        setPendingAction(null)
        setActionError(null)
        setError(`${result.message || result.status} (${copy.auditRecorded}: ${result.audit_id})`)
        return
      }
      setPendingAction(null)
      setNotice(`${result.message} (${copy.auditRecorded}: ${result.audit_id})`)
      await Promise.all([loadClusterHeader(), loadTabData()])
    } catch (err) {
      setPendingAction(null)
      setActionError(null)
      setError(err instanceof Error ? err.message : copy.errorFallback)
    } finally {
      setActionExecuting(false)
    }
  }, [activeTarget, copy.auditRecorded, copy.errorFallback, loadClusterHeader, loadTabData, pendingAction])

  const workloadColumns = useMemo<DataTableColumn<K8sWorkload>[]>(
    () => [
      {
        id: "kind",
        header: copy.colKind,
        accessor: (row) => row.kind,
        nowrap: true,
        hideBelow: "sm",
        cell: (row) => <Badge tone="neutral">{row.kind}</Badge>,
      },
      {
        id: "namespace",
        header: copy.colNamespace,
        accessor: (row) => row.namespace,
        nowrap: true,
        hideBelow: "md",
        cell: (row) => <span className="font-mono text-xs text-muted">{row.namespace}</span>,
      },
      {
        id: "name",
        header: copy.colName,
        accessor: (row) => row.name,
        cell: (row) => (
          <div className="min-w-0 max-w-[11rem] space-y-0.5 sm:max-w-[14rem]">
            <span title={row.name} className="block min-w-0 truncate font-semibold text-ink">
              {row.name}
            </span>
            <span className="block font-mono text-[10px] text-muted sm:hidden">
              {row.kind} · {row.ready}/{row.desired}
            </span>
          </div>
        ),
      },
      {
        id: "ready",
        header: copy.colReplicas,
        accessor: (row) => row.ready,
        numeric: true,
        align: "right",
        nowrap: true,
        hideBelow: "sm",
        cell: (row) => (
          <span className="font-mono text-xs tabular-nums text-ink">
            {row.ready}/{row.desired}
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
        id: "gitops",
        header: copy.colGitops,
        accessor: (row) => (row.gitops_managed ? row.gitops_app ?? "yes" : ""),
        nowrap: true,
        hideBelow: "lg",
        cell: (row) =>
          row.gitops_managed ? (
            <PluginLink
              pluginId="gitops_argocd"
              to={row.gitops_app ? `?app=${encodeURIComponent(row.gitops_app)}` : ""}
              onClick={(e) => e.stopPropagation()}
              className="inline-flex max-w-[9.5rem] items-center gap-1 whitespace-nowrap text-xs font-medium text-muted transition-colors hover:text-accent"
            >
              <GitBranch className="h-3 w-3 shrink-0" aria-hidden="true" />
              <span className="truncate">{row.gitops_app ?? copy.gitopsManaged}</span>
            </PluginLink>
          ) : (
            <span className="text-xs text-muted">—</span>
          ),
      },
      {
        id: "images",
        header: copy.colImages,
        accessor: (row) => row.images.join(" "),
        hideBelow: "xl",
        cell: (row) => {
          const first = row.images[0]
          if (!first) return <span className="text-xs text-muted">—</span>
          const extra = row.images.length - 1
          return (
            <div className="flex min-w-0 max-w-[11.5rem] items-center gap-1" title={row.images.join(", ")}>
              <span className="min-w-0 flex-1 truncate font-mono text-[11px] text-muted">{first}</span>
              {extra > 0 ? <Badge tone="neutral">+{extra}</Badge> : null}
            </div>
          )
        },
      },
      {
        id: "actions",
        header: copy.colActions,
        align: "right",
        sticky: "right",
        nowrap: true,
        cell: (row) => {
          const gitopsApp = row.gitops_managed ? row.gitops_app ?? row.name : null
          const canAggregateLogs = LOGGABLE_WORKLOAD_KINDS.has(row.kind)
          const menu: RowActionMenuEntry[] = [
            {
              id: "manifest",
              label: copy.actionManifest,
              icon: <FileCode2 className="h-3.5 w-3.5" aria-hidden="true" />,
              onClick: () => void openManifest(row),
            },
            ...(canAggregateLogs
              ? [
                  {
                    id: "workload_logs",
                    label: copy.actionLogs,
                    icon: <ScrollText className="h-3.5 w-3.5" aria-hidden="true" />,
                    onClick: () => setWorkloadLogsTarget(row),
                  },
                ]
              : []),
            ...(row.allowed_actions.includes("rollout_restart")
              ? [
                  {
                    id: "restart",
                    label: copy.actionRestart,
                    icon: <RotateCw className="h-3.5 w-3.5" aria-hidden="true" />,
                    onClick: () =>
                      void previewAction(
                        { action: "rollout_restart", namespace: row.namespace, kind: row.kind, name: row.name },
                        gitopsApp,
                      ),
                  },
                ]
              : []),
            ...(row.allowed_actions.includes("scale")
              ? [
                  {
                    id: "scale",
                    label: copy.actionScale,
                    icon: <Scale className="h-3.5 w-3.5" aria-hidden="true" />,
                    onClick: () => setScaleTarget(row),
                  },
                ]
              : []),
            ...(row.allowed_actions.includes("trigger_cronjob")
              ? [
                  {
                    id: "trigger",
                    label: copy.actionTrigger,
                    icon: <Play className="h-3.5 w-3.5" aria-hidden="true" />,
                    onClick: () =>
                      void previewAction(
                        { action: "trigger_cronjob", namespace: row.namespace, kind: row.kind, name: row.name },
                        gitopsApp,
                      ),
                  },
                ]
              : []),
          ]

          return (
            <RowActions
              inline={[
                {
                  id: "manifest",
                  label: copy.actionManifest,
                  icon: <FileCode2 className="h-3.5 w-3.5" aria-hidden="true" />,
                  onClick: () => void openManifest(row),
                },
                ...(canAggregateLogs
                  ? [
                      {
                        id: "workload_logs",
                        label: copy.actionLogs,
                        icon: <ScrollText className="h-3.5 w-3.5" aria-hidden="true" />,
                        onClick: () => setWorkloadLogsTarget(row),
                      },
                    ]
                  : []),
              ]}
              menu={menu}
            />
          )
        },
      },
    ],
    [copy, openManifest, previewAction],
  )

  const podColumns = useMemo<DataTableColumn<K8sPod>[]>(
    () => [
      {
        id: "namespace",
        header: copy.colNamespace,
        accessor: (row) => row.namespace,
        nowrap: true,
        hideBelow: "md",
        cell: (row) => <span className="font-mono text-xs text-muted">{row.namespace}</span>,
      },
      {
        id: "name",
        header: copy.colName,
        accessor: (row) => row.name,
        cell: (row) => (
          <div className="min-w-0 max-w-[10.5rem] space-y-0.5 sm:max-w-[16rem]">
            <span
              title={row.name}
              className="block min-w-0 truncate font-mono text-xs font-semibold text-ink"
            >
              {row.name}
            </span>
            <span className="block font-mono text-[10px] text-muted sm:hidden">
              {row.ready}
              {row.restarts > 0 ? ` · ${row.restarts}↻` : ""}
            </span>
            {row.waiting_reason || row.last_termination_reason ? (
              <div className="flex flex-wrap gap-1 text-[10px]">
                {row.waiting_reason ? (
                  <Badge tone={isDangerWaitingReason(row.waiting_reason) ? "danger" : "warning"}>
                    {row.waiting_reason}
                  </Badge>
                ) : null}
                {row.last_termination_reason ? (
                  <Badge tone={terminationBadgeTone(row.last_termination_reason, row.last_exit_code)}>
                    {row.last_termination_reason}
                    {row.last_exit_code !== null && row.last_exit_code !== undefined
                      ? ` (${row.last_exit_code})`
                      : ""}
                  </Badge>
                ) : null}
              </div>
            ) : null}
          </div>
        ),
      },
      {
        id: "phase",
        header: copy.colPhase,
        accessor: (row) => row.phase,
        nowrap: true,
        cell: (row) => <Status value={row.phase} />,
      },
      {
        id: "ready",
        header: copy.colReplicas,
        accessor: (row) => row.ready,
        numeric: true,
        align: "right",
        nowrap: true,
        hideBelow: "sm",
        cell: (row) => <span className="font-mono text-xs tabular-nums text-ink">{row.ready}</span>,
      },
      {
        id: "restarts",
        header: copy.colRestarts,
        accessor: (row) => row.restarts,
        numeric: true,
        align: "right",
        nowrap: true,
        hideBelow: "sm",
        cell: (row) => {
          if (row.restarts >= 10) {
            return (
              <span className="inline-flex items-center rounded bg-danger-soft px-1.5 py-0.5 font-mono text-xs font-semibold tabular-nums text-danger-ink">
                {row.restarts}
              </span>
            )
          }
          if (row.restarts > 0) {
            return (
              <span className="inline-flex items-center rounded bg-warning-soft px-1.5 py-0.5 font-mono text-xs font-semibold tabular-nums text-warning-ink">
                {row.restarts}
              </span>
            )
          }
          return <span className="font-mono text-xs tabular-nums text-muted">0</span>
        },
      },
      {
        id: "node_name",
        header: copy.colNode,
        accessor: (row) => row.node_name,
        nowrap: true,
        hideBelow: "lg",
        cell: (row) => <span className="font-mono text-xs text-muted">{row.node_name || "—"}</span>,
      },
      {
        id: "pod_ip",
        header: copy.colIp,
        accessor: (row) => row.pod_ip,
        nowrap: true,
        hideBelow: "xl",
        cell: (row) => <span className="font-mono text-xs tabular-nums text-muted">{row.pod_ip || "—"}</span>,
      },
      {
        id: "actions",
        header: copy.colActions,
        align: "right",
        sticky: "right",
        nowrap: true,
        cell: (row) => {
          const inline = [
            {
              id: "logs",
              label: copy.actionLogs,
              icon: <ScrollText className="h-3.5 w-3.5" aria-hidden="true" />,
              onClick: () => setPodInspect({ pod: row, tab: "logs" }),
            },
            ...(row.exec_allowed
              ? [
                  {
                    id: "exec",
                    label: copy.actionExec,
                    icon: <Terminal className="h-3.5 w-3.5" aria-hidden="true" />,
                    onClick: () => setPodInspect({ pod: row, tab: "exec" }),
                  },
                ]
              : []),
          ]
          const menu: RowActionMenuEntry[] = [
            {
              id: "logs",
              label: copy.actionLogs,
              icon: <ScrollText className="h-3.5 w-3.5" aria-hidden="true" />,
              onClick: () => setPodInspect({ pod: row, tab: "logs" }),
            },
            {
              id: "diagnostics",
              label: copy.actionDiagnostics,
              icon: <Stethoscope className="h-3.5 w-3.5" aria-hidden="true" />,
              onClick: () => setPodInspect({ pod: row, tab: "diagnostics" }),
            },
            ...(row.exec_allowed
              ? [
                  {
                    id: "exec",
                    label: copy.actionExec,
                    icon: <Terminal className="h-3.5 w-3.5" aria-hidden="true" />,
                    onClick: () => setPodInspect({ pod: row, tab: "exec" }),
                  },
                ]
              : []),
            ...(row.delete_allowed
              ? [
                  "separator" as const,
                  {
                    id: "delete",
                    label: copy.actionDelete,
                    tone: "danger" as const,
                    icon: <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />,
                    onClick: () =>
                      void previewAction({
                        action: "delete_pod",
                        namespace: row.namespace,
                        kind: "Pod",
                        name: row.name,
                      }),
                  },
                ]
              : []),
          ]
          return <RowActions inline={inline} menu={menu} />
        },
      },
    ],
    [copy, previewAction],
  )

  const nodeColumns = useMemo<DataTableColumn<K8sNodeDetail>[]>(
    () => [
      {
        id: "name",
        header: copy.colName,
        accessor: (r) => r.name,
        minWidth: 160,
        cell: (r) => (
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="font-mono text-xs font-semibold text-ink">{r.name}</span>
            {r.unschedulable ? <Badge tone="warning">{copy.nodeCordoned}</Badge> : null}
          </div>
        ),
      },
      {
        id: "status",
        header: copy.colStatus,
        accessor: (r) => (r.ready ? "ready" : "not_ready"),
        nowrap: true,
        cell: (r) => (
          <Status
            value={r.ready ? "healthy" : "error"}
            label={r.ready ? copy.nodeReady : copy.nodeNotReady}
          />
        ),
      },
      {
        id: "roles",
        header: copy.colRoles,
        accessor: (r) => r.roles.join(","),
        hideBelow: "md",
        cell: (r) =>
          r.roles.length > 0 ? (
            <div className="flex flex-wrap gap-1">
              {r.roles.map((role) => (
                <Badge key={role} tone="neutral">
                  {role}
                </Badge>
              ))}
            </div>
          ) : (
            <span className="text-xs text-muted">—</span>
          ),
      },
      {
        id: "resources",
        header: copy.colResources,
        minWidth: 220,
        cell: (r) => <NodeBars node={r} copy={copy} />,
      },
      {
        id: "pods",
        header: copy.colPods,
        accessor: (r) => r.pod_count,
        numeric: true,
        align: "right",
        nowrap: true,
        cell: (r) => <span className="font-mono text-xs tabular-nums text-ink">{r.pod_count}</span>,
      },
      {
        id: "taints",
        header: copy.colTaints,
        accessor: (r) => r.taints.join(", "),
        hideBelow: "lg",
        cell: (r) =>
          r.taints.length > 0 ? (
            <div className="flex flex-wrap gap-1">
              {r.taints.map((taint) => (
                <Badge key={taint} tone="neutral">
                  {taint}
                </Badge>
              ))}
            </div>
          ) : (
            <span className="text-xs text-muted">—</span>
          ),
      },
      {
        id: "version",
        header: copy.colVersion,
        accessor: (r) => r.version,
        hideBelow: "xl",
        nowrap: true,
        cell: (r) => (
          <span className="font-mono text-xs text-muted">
            {r.version}
            {r.internal_ip ? ` · ${r.internal_ip}` : ""}
          </span>
        ),
      },
      {
        id: "actions",
        header: copy.colActions,
        align: "right",
        sticky: "right",
        nowrap: true,
        cell: (r) => {
          const inline = [
            ...(r.allowed_actions.includes("cordon")
              ? [
                  {
                    id: "cordon",
                    label: copy.actionCordon,
                    icon: <ShieldOff className="h-3.5 w-3.5" aria-hidden="true" />,
                    onClick: () =>
                      void previewAction({ action: "cordon", namespace: "", kind: "Node", name: r.name }),
                  },
                ]
              : []),
            ...(r.allowed_actions.includes("uncordon")
              ? [
                  {
                    id: "uncordon",
                    label: copy.actionUncordon,
                    icon: <ShieldCheck className="h-3.5 w-3.5" aria-hidden="true" />,
                    onClick: () =>
                      void previewAction({ action: "uncordon", namespace: "", kind: "Node", name: r.name }),
                  },
                ]
              : []),
          ]
          const menu: RowActionMenuEntry[] = [
            ...(r.allowed_actions.includes("cordon")
              ? [
                  {
                    id: "cordon",
                    label: copy.actionCordon,
                    icon: <ShieldOff className="h-3.5 w-3.5" aria-hidden="true" />,
                    onClick: () =>
                      void previewAction({ action: "cordon", namespace: "", kind: "Node", name: r.name }),
                  },
                ]
              : []),
            ...(r.allowed_actions.includes("uncordon")
              ? [
                  {
                    id: "uncordon",
                    label: copy.actionUncordon,
                    icon: <ShieldCheck className="h-3.5 w-3.5" aria-hidden="true" />,
                    onClick: () =>
                      void previewAction({ action: "uncordon", namespace: "", kind: "Node", name: r.name }),
                  },
                ]
              : []),
            ...(r.allowed_actions.includes("drain")
              ? [
                  "separator" as const,
                  {
                    id: "drain",
                    label: copy.actionDrain,
                    tone: "danger" as const,
                    icon: <ShieldAlert className="h-3.5 w-3.5" aria-hidden="true" />,
                    onClick: () =>
                      void previewAction({ action: "drain", namespace: "", kind: "Node", name: r.name }),
                  },
                ]
              : []),
          ]
          return menu.length > 0 ? <RowActions inline={inline} menu={menu} /> : <span className="text-xs text-muted">—</span>
        },
      },
    ],
    [copy, previewAction],
  )

  const serviceColumns = useMemo<DataTableColumn<K8sService>[]>(
    () => [
      { id: "ns", header: copy.colNamespace, accessor: (r) => r.namespace, nowrap: true, cell: (r) => <span className="font-mono text-xs text-muted">{r.namespace}</span> },
      { id: "name", header: copy.colName, accessor: (r) => r.name, truncate: true, cell: (r) => <span className="font-semibold text-ink">{r.name}</span> },
      { id: "type", header: copy.colType, accessor: (r) => r.type, nowrap: true, cell: (r) => <Badge tone="neutral">{r.type}</Badge> },
      { id: "ip", header: copy.colClusterIp, accessor: (r) => r.cluster_ip, nowrap: true, cell: (r) => <span className="font-mono text-xs tabular-nums">{r.cluster_ip || "—"}</span> },
      { id: "ports", header: copy.colPorts, accessor: (r) => r.ports.join(", "), truncate: true, cell: (r) => <span className="font-mono text-xs text-muted">{r.ports.join(", ") || "—"}</span> },
    ],
    [copy],
  )

  const routeColumns = useMemo<DataTableColumn<K8sHttpRoute>[]>(
    () => [
      { id: "ns", header: copy.colNamespace, accessor: (r) => r.namespace, nowrap: true, cell: (r) => <span className="font-mono text-xs text-muted">{r.namespace}</span> },
      { id: "name", header: copy.colName, accessor: (r) => r.name, truncate: true, cell: (r) => <span className="font-semibold text-ink">{r.name}</span> },
      { id: "hosts", header: copy.colHosts, accessor: (r) => r.hostnames.join(", "), truncate: true, cell: (r) => <span className="font-mono text-xs text-ink">{r.hostnames.join(", ")}</span> },
      { id: "backends", header: copy.colBackends, accessor: (r) => (r.backend_refs ?? []).join(", "), truncate: true, hideBelow: "lg", cell: (r) => <span className="font-mono text-xs text-muted">{(r.backend_refs ?? []).join(", ") || "—"}</span> },
      { id: "gateways", header: copy.colGateways, accessor: (r) => r.gateways.join(", "), truncate: true, hideBelow: "md", cell: (r) => <span className="font-mono text-xs text-muted">{r.gateways.join(", ")}</span> },
      { id: "accepted", header: copy.colAccepted, accessor: (r) => String(r.accepted), nowrap: true, cell: (r) => <Status value={r.accepted ? "ok" : "error"} label={r.accepted ? copy.acceptedTrue : copy.acceptedFalse} /> },
    ],
    [copy],
  )

  const certColumns = useMemo<DataTableColumn<K8sCertificate>[]>(
    () => [
      { id: "ns", header: copy.colNamespace, accessor: (r) => r.namespace, nowrap: true, cell: (r) => <span className="font-mono text-xs text-muted">{r.namespace}</span> },
      { id: "name", header: copy.colName, accessor: (r) => r.name, truncate: true, cell: (r) => <span className="font-semibold text-ink">{r.name}</span> },
      { id: "ready", header: copy.colStatus, accessor: (r) => String(r.ready), nowrap: true, cell: (r) => <Status value={r.ready ? "healthy" : "warning"} label={r.ready ? copy.nodeReady : copy.nodeNotReady} /> },
      { id: "not_after", header: copy.colExpires, accessor: (r) => r.not_after, nowrap: true, cell: (r) => <RelativeTime value={r.not_after} className="text-xs text-muted" /> },
    ],
    [copy],
  )

  const pvcColumns = useMemo<DataTableColumn<K8sPvc>[]>(
    () => [
      { id: "ns", header: copy.colNamespace, accessor: (r) => r.namespace, nowrap: true, cell: (r) => <span className="font-mono text-xs text-muted">{r.namespace}</span> },
      { id: "name", header: copy.colName, accessor: (r) => r.name, truncate: true, cell: (r) => <span className="font-semibold text-ink">{r.name}</span> },
      {
        id: "phase",
        header: copy.colPhase,
        accessor: (r) => r.phase,
        nowrap: true,
        cell: (r) => {
          const mapped = localizedPvcPhase(r.phase, copy)
          return <Status value={mapped.status} label={mapped.label} />
        },
      },
      {
        id: "cap",
        header: copy.colCapacity,
        accessor: (r) => r.capacity,
        nowrap: true,
        numeric: true,
        cell: (r) => (
          <span className="font-mono text-xs tabular-nums">
            {r.shared_fs && r.capacity
              ? copy.pvcClaimLabel.replace("{size}", r.capacity)
              : r.capacity || "—"}
          </span>
        ),
      },
      {
        id: "usage",
        header: copy.colUsage,
        accessor: (r) => r.used_percent ?? -1,
        minWidth: 180,
        cell: (r) => {
          if (r.used_bytes === null || r.used_bytes === undefined || r.used_percent === null || r.used_percent === undefined) {
            return <span className="text-xs text-muted">—</span>
          }
          const pct = Math.max(0, Math.min(100, r.used_percent))
          const poolCap = r.fs_capacity_bytes ?? r.capacity_bytes
          const usageText = r.shared_fs
            ? poolCap && poolCap > 0
              ? `${copy.pvcNodePool} ${pct.toFixed(0)}% (${formatBytesCompact(r.used_bytes)} / ${formatBytesCompact(poolCap)})`
              : `${copy.pvcNodePool} ${pct.toFixed(0)}% (${formatBytesCompact(r.used_bytes)})`
            : `${formatBytesCompact(r.used_bytes)} (${pct.toFixed(0)}%)`
          return (
            <div data-testid="k8s-pvc-usage-bar" className="flex items-center gap-2 text-[11px] tabular-nums">
              <span className="h-1.5 w-16 shrink-0 overflow-hidden rounded-sm bg-neutral-soft">
                <span className={`block h-full ${barToneClass(pct)}`} style={{ width: `${pct}%` }} />
              </span>
              <span className="font-mono text-ink">{usageText}</span>
            </div>
          )
        },
      },
      { id: "sc", header: copy.colStorageClass, accessor: (r) => r.storage_class, nowrap: true, cell: (r) => <span className="font-mono text-xs text-muted">{r.storage_class || "—"}</span> },
    ],
    [copy],
  )

  const eventColumns = useMemo<DataTableColumn<K8sEvent>[]>(
    () => [
      { id: "type", header: copy.colType, accessor: (r) => r.type, nowrap: true, cell: (r) => <Status value={r.type} /> },
      { id: "reason", header: copy.colReason, accessor: (r) => r.reason, nowrap: true, cell: (r) => <span className="font-semibold text-ink">{r.reason}</span> },
      { id: "object", header: copy.colObject, accessor: (r) => r.involved_object, truncate: true, width: 220, cell: (r) => <span className="font-mono text-xs text-ink">{r.involved_object}</span> },
      { id: "ns", header: copy.colNamespace, accessor: (r) => r.namespace, nowrap: true, hideBelow: "md", cell: (r) => <span className="font-mono text-xs text-muted">{r.namespace}</span> },
      { id: "count", header: copy.colCount, accessor: (r) => r.count, numeric: true, align: "right", nowrap: true, cell: (r) => <span className="font-mono text-xs tabular-nums">{r.count}</span> },
      { id: "last", header: copy.colLastSeen, accessor: (r) => r.last_seen, numeric: true, nowrap: true, cell: (r) => <RelativeTime value={r.last_seen} className="text-xs text-muted" /> },
      { id: "msg", header: copy.colMessage, accessor: (r) => r.message, truncate: true, minWidth: 220, cell: (r) => <span className="text-xs text-ink">{r.message}</span> },
    ],
    [copy],
  )

  const sortedWorkloads = useMemo(
    () =>
      [...workloads].sort(
        (a, b) =>
          workloadSeverityRank(a) - workloadSeverityRank(b)
          || a.namespace.localeCompare(b.namespace)
          || a.kind.localeCompare(b.kind)
          || a.name.localeCompare(b.name),
      ),
    [workloads],
  )
  const unhealthyWorkloadCount = useMemo(
    () => sortedWorkloads.filter((w) => w.status !== "healthy").length,
    [sortedWorkloads],
  )
  const completedJobWorkloadCount = useMemo(
    () => sortedWorkloads.filter((w) => w.kind === "Job" && w.status === "healthy").length,
    [sortedWorkloads],
  )
  const filteredWorkloads = useMemo(() => {
    const q = searchQuery.trim().toLowerCase()
    return sortedWorkloads.filter((w) => {
      if (workloadsUnhealthyOnly && w.status === "healthy") return false
      if (workloadsHideCompletedJobs && w.kind === "Job" && w.status === "healthy") return false
      if (!q) return true
      return (
        w.name.toLowerCase().includes(q)
        || w.namespace.toLowerCase().includes(q)
        || w.kind.toLowerCase().includes(q)
        || w.status.toLowerCase().includes(q)
        || (w.gitops_app ?? "").toLowerCase().includes(q)
        || w.images.some((img) => img.toLowerCase().includes(q))
      )
    })
  }, [searchQuery, sortedWorkloads, workloadsHideCompletedJobs, workloadsUnhealthyOnly])

  const sortedPods = useMemo(
    () =>
      [...pods].sort(
        (a, b) =>
          podSeverityRank(a) - podSeverityRank(b)
          || a.namespace.localeCompare(b.namespace)
          || a.name.localeCompare(b.name),
      ),
    [pods],
  )
  const unhealthyPodCount = useMemo(
    () => sortedPods.filter(isPodUnhealthy).length,
    [sortedPods],
  )
  const completedJobPodCount = useMemo(
    () => sortedPods.filter((p) => p.phase === "Succeeded").length,
    [sortedPods],
  )
  const filteredPods = useMemo(() => {
    const q = searchQuery.trim().toLowerCase()
    return sortedPods.filter((p) => {
      if (podsUnhealthyOnly && !isPodUnhealthy(p)) return false
      if (podsHideCompletedJobs && p.phase === "Succeeded") return false
      if (!q) return true
      return (
        p.name.toLowerCase().includes(q)
        || p.namespace.toLowerCase().includes(q)
        || p.phase.toLowerCase().includes(q)
        || (p.node_name ?? "").toLowerCase().includes(q)
        || (p.pod_ip ?? "").toLowerCase().includes(q)
        || (p.waiting_reason ?? "").toLowerCase().includes(q)
        || (p.last_termination_reason ?? "").toLowerCase().includes(q)
      )
    })
  }, [podsHideCompletedJobs, podsUnhealthyOnly, searchQuery, sortedPods])

  const filteredServices = useMemo(() => {
    const q = searchQuery.trim().toLowerCase()
    const items = network?.services ?? []
    if (!q) return items
    return items.filter(
      (s) =>
        s.name.toLowerCase().includes(q)
        || s.namespace.toLowerCase().includes(q)
        || s.type.toLowerCase().includes(q)
        || (s.cluster_ip ?? "").toLowerCase().includes(q)
        || s.ports.some((p) => p.toLowerCase().includes(q)),
    )
  }, [network?.services, searchQuery])

  const filteredRoutes = useMemo(() => {
    const q = searchQuery.trim().toLowerCase()
    const items = network?.http_routes ?? []
    if (!q) return items
    return items.filter(
      (r) =>
        r.name.toLowerCase().includes(q)
        || r.namespace.toLowerCase().includes(q)
        || r.hostnames.some((h) => h.toLowerCase().includes(q))
        || r.gateways.some((g) => g.toLowerCase().includes(q))
        || (r.backend_refs ?? []).some((b) => b.toLowerCase().includes(q)),
    )
  }, [network?.http_routes, searchQuery])

  const filteredCerts = useMemo(() => {
    const q = certSearchQuery.trim().toLowerCase()
    const items = network?.certificates ?? []
    if (!q) return items
    return items.filter(
      (c) =>
        c.name.toLowerCase().includes(q)
        || c.namespace.toLowerCase().includes(q),
    )
  }, [certSearchQuery, network?.certificates])

  const filteredPvcs = useMemo(() => {
    const q = searchQuery.trim().toLowerCase()
    if (!q) return pvcs
    return pvcs.filter(
      (p) =>
        p.name.toLowerCase().includes(q)
        || p.namespace.toLowerCase().includes(q)
        || p.phase.toLowerCase().includes(q)
        || (p.storage_class ?? "").toLowerCase().includes(q),
    )
  }, [pvcs, searchQuery])

  const sortedEvents = useMemo(() => {
    return [...events].sort((a, b) => {
      const ta = Date.parse(a.last_seen)
      const tb = Date.parse(b.last_seen)
      const va = Number.isFinite(ta) ? ta : -Infinity
      const vb = Number.isFinite(tb) ? tb : -Infinity
      if (vb !== va) return vb - va
      return b.last_seen.localeCompare(a.last_seen)
    })
  }, [events])

  const filteredEvents = useMemo(() => {
    const q = searchQuery.trim().toLowerCase()
    if (!q) return sortedEvents
    return sortedEvents.filter(
      (ev) =>
        ev.reason.toLowerCase().includes(q)
        || ev.involved_object.toLowerCase().includes(q)
        || ev.namespace.toLowerCase().includes(q)
        || ev.message.toLowerCase().includes(q)
        || ev.type.toLowerCase().includes(q),
    )
  }, [searchQuery, sortedEvents])

  if (loading && !summary) {
    return <StatePanel kind="loading" title={copy.loadingTitle} />
  }

  if (error && !summary) {
    return <StatePanel kind="error" title={copy.errorTitle} description={error} onRetry={() => loadClusterHeader()} />
  }

  if (summary && !summary.configured) {
    return (
      <div className="space-y-4">
        {targets.length > 1 ? (
          <PageHeader
            title={copy.title}
            actions={
              <TargetSwitcher
                label={copy.clusterLabel}
                targets={targets}
                value={selectedTarget}
                onChange={handleTargetChange}
              />
            }
          />
        ) : null}
        <StatePanel kind="empty" title={copy.unconfiguredTitle} description={copy.unconfiguredDescription} />
      </div>
    )
  }

  const nodes = summary?.nodes ?? []
  const nodesReady = nodes.filter((n) => n.ready).length
  const singleNode = nodes.length === 1 ? nodes[0] : null
  const primaryVersion = nodes[0]?.version ?? ""
  const activeNsMeta = namespaces.find((ns) => ns.name === selectedNs)

  const confirmRequest: ConfirmActionRequest | null = pendingAction
    ? {
        title: copy.confirmTitle,
        description: pendingAction.preview.summary,
        risk: pendingAction.preview.risk,
        targetLabel: copy.confirmTarget,
        targetValue: pendingAction.preview.target,
        confirmButtonLabel: copy.confirmBtn,
        cancelButtonLabel: copy.cancelBtn,
        warningBanner: pendingAction.preview.warnings.length > 0
          ? pendingAction.preview.warnings.join(" · ")
          : undefined,
        argocdManagedWarning: pendingAction.argocdWarning,
      }
    : null

  const singleCpuPct = singleNode ? ratioPct(singleNode.cpu_usage_cores, singleNode.cpu_capacity_cores) : null
  const singleMemPct = singleNode ? ratioPct(singleNode.mem_usage_bytes, singleNode.mem_capacity_bytes) : null
  const singleNodeValue = singleNode
    ? singleCpuPct !== null || singleMemPct !== null
      ? `${copy.nodeCpu} ${singleCpuPct !== null ? `${singleCpuPct.toFixed(0)}%` : copy.noMetrics} · ${copy.nodeMem} ${singleMemPct !== null ? `${singleMemPct.toFixed(0)}%` : copy.noMetrics}`
      : copy.noMetrics
    : ""

  const podsRunning = summary?.counts.pods_running ?? 0
  const podsTotal = summary?.counts.pods_total ?? 0
  const podsSucceeded = summary?.counts.pods_succeeded ?? 0
  const podsFailed = summary?.counts.pods_failed ?? 0
  const podsPending = summary?.counts.pods_pending ?? 0
  const podsUnhealthy = summary?.counts.pods_unhealthy ?? 0
  const podsIssueCount = Math.max(podsFailed, podsUnhealthy)
  const podDetailParts: string[] = []
  if (podsFailed > 0) podDetailParts.push(`${podsFailed} ${copy.podsFailedWord}`)
  if (podsUnhealthy > podsFailed) podDetailParts.push(`${podsUnhealthy - podsFailed} ${copy.podsUnhealthyWord}`)
  if (podsPending > 0) podDetailParts.push(`${podsPending} ${copy.podsPendingWord}`)
  if (podsSucceeded > 0) podDetailParts.push(`${podsSucceeded} ${copy.podsSucceededWord}`)
  if (singleNode) podDetailParts.push(`${summary?.counts.namespaces ?? 0} ${copy.namespacesCount}`)

  const workloadToolbar = (
    <div className="flex flex-wrap items-center gap-2">
      <TableSearchInput
        value={searchQuery}
        onChange={handleSearchChange}
        placeholder={copy.searchWorkloads}
        clearLabel={copy.close}
      />
      <select
        aria-label={copy.kindFilter}
        value={kindFilter}
        onChange={(e) => setKindFilter(e.target.value)}
        className="h-7 rounded-md border border-line bg-panel px-2 text-xs text-ink"
      >
        <option value="">{copy.allKinds}</option>
        {["Deployment", "StatefulSet", "DaemonSet", "CronJob", "Job"].map((k) => (
          <option key={k} value={k}>
            {k}
          </option>
        ))}
      </select>
      <FilterTogglePill
        label={copy.unhealthyOnly}
        count={unhealthyWorkloadCount}
        active={workloadsUnhealthyOnly}
        onClick={() => setWorkloadsUnhealthyOnly((prev) => !prev)}
      />
      <FilterTogglePill
        label={copy.hideCompletedJobs}
        count={completedJobWorkloadCount}
        active={workloadsHideCompletedJobs}
        onClick={() => setWorkloadsHideCompletedJobs((prev) => !prev)}
      />
    </div>
  )

  const podToolbar = (
    <div className="flex flex-wrap items-center gap-2">
      <TableSearchInput
        value={searchQuery}
        onChange={handleSearchChange}
        placeholder={copy.searchPods}
        clearLabel={copy.close}
      />
      <FilterTogglePill
        label={copy.unhealthyOnly}
        count={unhealthyPodCount}
        active={podsUnhealthyOnly}
        onClick={() => setPodsUnhealthyOnly((prev) => !prev)}
      />
      <FilterTogglePill
        label={copy.hideCompletedJobs}
        count={completedJobPodCount}
        active={podsHideCompletedJobs}
        onClick={() => setPodsHideCompletedJobs((prev) => !prev)}
      />
    </div>
  )

  const eventToolbar = (
    <div className="flex flex-wrap items-center gap-2">
      <TableSearchInput
        value={searchQuery}
        onChange={handleSearchChange}
        placeholder={copy.searchEvents}
        clearLabel={copy.close}
      />
      <div className="inline-flex rounded-md border border-line bg-panel p-0.5">
        {(
          [
            { id: "", label: copy.eventAll },
            { id: "Warning", label: copy.eventWarning },
            { id: "Normal", label: copy.eventNormal },
          ] as const
        ).map((opt) => (
          <button
            key={opt.id || "all"}
            type="button"
            onClick={() => handleEventTypeChange(opt.id)}
            className={`rounded px-2 py-0.5 text-xs font-medium transition-colors ${
              eventTypeFilter === opt.id ? "bg-accent-soft text-accent" : "text-muted hover:text-ink"
            }`}
          >
            {opt.label}
          </button>
        ))}
      </div>
    </div>
  )

  return (
    <div className="space-y-4">
      <PageHeader
        title={copy.title}
        meta={
          <>
            {summary?.cluster_name ? <span className="font-mono font-medium text-ink">{summary.cluster_name}</span> : null}
            {primaryVersion ? (
              <>
                <span aria-hidden="true">·</span>
                <span className="font-mono">{primaryVersion}</span>
              </>
            ) : null}
            <span aria-hidden="true">·</span>
            <span className="tabular-nums">
              {nodesReady}/{nodes.length} {copy.nodesWord}
            </span>
            {summary?.read_only ? <Badge tone="warning">{copy.readOnlyBadge}</Badge> : null}
          </>
        }
        actions={
          <div className="flex flex-wrap items-center gap-1.5">
            {targets.length > 1 ? (
              <TargetSwitcher
                label={copy.clusterLabel}
                targets={targets}
                value={selectedTarget}
                onChange={handleTargetChange}
              />
            ) : null}
            {(summary?.links ?? []).map((link) => (
              <a
                key={link.href}
                href={link.href}
                target="_blank"
                rel="noreferrer"
                className="inline-flex h-8 items-center gap-1.5 rounded-md border border-line bg-panel px-2.5 text-xs font-medium text-ink transition-colors hover:bg-neutral-soft"
              >
                <span>{link.label}</span>
                <ExternalLink className="h-3.5 w-3.5 text-muted" aria-hidden="true" />
              </a>
            ))}
            <Button
              type="button"
              variant="secondary"
              size="small"
              disabled={loading || tabLoading}
              aria-label={copy.refresh}
              title={copy.refresh}
              onClick={() => {
                void loadClusterHeader()
                void loadTabData()
              }}
              className="h-8 w-8 p-0"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading || tabLoading ? "animate-spin" : ""}`} aria-hidden="true" />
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

      <StatGrid data-testid="k8s-counts-bar">
        {singleNode ? (
          <StatTile
            data-testid="k8s-nodes-grid"
            label={`${copy.nodeTile} · ${singleNode.name}`}
            meta={
              <Status
                value={singleNode.ready ? "online" : "error"}
                variant="dot"
                label={singleNode.ready ? copy.nodeReady : copy.nodeNotReady}
              />
            }
            value={singleNodeValue}
            detail={<NodeBars node={singleNode} copy={copy} />}
          />
        ) : (
          <StatTile label={copy.namespacesCount} value={summary?.counts.namespaces ?? 0} />
        )}
        <StatTile
          label={copy.podsCount}
          tone={podsFailed > 0 ? "danger" : podsUnhealthy > 0 ? "warning" : "default"}
          meta={
            podsIssueCount > 0 ? (
              <Badge tone={podsFailed > 0 ? "danger" : "warning"}>
                {podsFailed > 0
                  ? `${podsFailed} ${copy.podsFailedWord}`
                  : `${podsUnhealthy} ${copy.podsUnhealthyWord}`}
              </Badge>
            ) : undefined
          }
          value={
            podsSucceeded > 0 || podsIssueCount > 0
              ? `${podsRunning} ${copy.podsRunningWord}`
              : `${podsRunning} / ${podsTotal}`
          }
          detail={podDetailParts.length > 0 ? podDetailParts.join(" · ") : undefined}
          role="button"
          tabIndex={0}
          onClick={() => {
            if (podsIssueCount > 0) setPodsUnhealthyOnly(true)
            handleTabSelect("pods")
          }}
          onKeyDown={(e) => {
            if (e.key === "Enter" || e.key === " ") {
              e.preventDefault()
              if (podsIssueCount > 0) setPodsUnhealthyOnly(true)
              handleTabSelect("pods")
            }
          }}
          className="cursor-pointer transition-colors hover:border-accent/60"
          data-testid="k8s-pods-tile"
        />
        <StatTile label={copy.deploymentsCount} value={summary?.counts.deployments ?? 0} />
        <StatTile
          label={copy.warningsCount}
          value={summary?.counts.warning_events ?? 0}
          tone={(summary?.counts.warning_events ?? 0) > 0 ? "warning" : "default"}
          role="button"
          tabIndex={0}
          onClick={() => {
            setEventTypeFilter("Warning")
            setTab("events")
            updateUrlParams({ tab: "events", eventType: "Warning" })
          }}
          onKeyDown={(e) => {
            if (e.key === "Enter" || e.key === " ") {
              e.preventDefault()
              setEventTypeFilter("Warning")
              setTab("events")
              updateUrlParams({ tab: "events", eventType: "Warning" })
            }
          }}
          className="cursor-pointer transition-colors hover:border-accent/60"
          data-testid="k8s-warnings-tile"
        />
      </StatGrid>

      {!singleNode && nodes.length > 0 ? (
        <StatGrid data-testid="k8s-nodes-grid">
          {nodes.map((node) => (
            <StatTile
              key={node.name}
              label={node.name}
              meta={
                <Status
                  value={node.ready ? "online" : "error"}
                  variant="dot"
                  label={node.ready ? copy.nodeReady : copy.nodeNotReady}
                />
              }
              value={node.version}
              detail={<NodeBars node={node} copy={copy} />}
            />
          ))}
        </StatGrid>
      ) : null}

      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line">
        <div className="flex flex-wrap gap-1" role="tablist">
          {(
            [
              { id: "workloads", label: copy.tabWorkloads, icon: Boxes },
              { id: "pods", label: copy.tabPods, icon: Terminal },
              { id: "nodes", label: copy.tabNodes, icon: Server },
              { id: "network", label: copy.tabNetStorage, icon: Network },
              { id: "events", label: copy.tabEvents, icon: Activity },
            ] as const
          ).map(({ id, label, icon: Icon }) => (
            <button
              key={id}
              type="button"
              role="tab"
              aria-selected={tab === id}
              onClick={() => handleTabSelect(id)}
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

        {tab !== "nodes" ? (
          <div className="flex flex-wrap items-center gap-2 pb-1.5 text-xs">
            <label className="inline-flex items-center gap-1.5">
              <span className="font-medium text-muted">{copy.namespaceFilter}</span>
              <select
                aria-label={copy.namespaceFilter}
                value={selectedNs}
                onChange={(e) => handleNsChange(e.target.value)}
                className="h-7 rounded-md border border-line bg-panel px-2 text-xs text-ink"
              >
                <option value="">{copy.allNamespaces}</option>
                {namespaces.map((ns) => (
                  <option key={ns.name} value={ns.name}>
                    {ns.name} ({ns.pod_count})
                  </option>
                ))}
              </select>
            </label>
            {activeNsMeta ? (
              <Badge tone={activeNsMeta.actions_allowed ? "success" : "neutral"}>
                {activeNsMeta.actions_allowed ? copy.nsActionsAllowed : copy.nsActionsReadOnly}
              </Badge>
            ) : null}
          </div>
        ) : null}
      </div>

      {tab === "workloads" ? (
        <DataTable
          columns={workloadColumns}
          rows={filteredWorkloads}
          rowKey={(r) => `${r.kind}:${r.namespace}:${r.name}`}
          density="compact"
          toolbar={workloadToolbar}
          loading={tabLoading}
          emptyTitle={copy.emptyWorkloadsTitle}
          onRowClick={(row) => void openManifest(row)}
          data-testid="k8s-workloads-table"
        />
      ) : null}

      {tab === "pods" ? (
        <DataTable
          columns={podColumns}
          rows={filteredPods}
          rowKey={(r) => `${r.namespace}:${r.name}`}
          density="compact"
          toolbar={podToolbar}
          loading={tabLoading}
          emptyTitle={copy.emptyPodsTitle}
          onRowClick={(row) => setPodInspect({ pod: row, tab: "logs" })}
          data-testid="k8s-pods-table"
        />
      ) : null}

      {tab === "nodes" ? (
        <DataTable
          columns={nodeColumns}
          rows={nodeDetails}
          rowKey={(r) => r.name}
          density="compact"
          searchable
          searchPlaceholder={copy.searchNodes}
          loading={tabLoading}
          emptyTitle={copy.emptyNodesTitle}
          data-testid="k8s-nodes-table"
        />
      ) : null}

      {tab === "network" ? (
        <div className="space-y-4">
          <div className="flex flex-wrap gap-1.5" role="tablist" aria-label={copy.tabNetStorage}>
            {(
              [
                {
                  id: "services",
                  label: copy.subTabServices,
                  count: network?.services.length ?? 0,
                },
                {
                  id: "routes_tls",
                  label: copy.subTabRoutesTls,
                  count: (network?.http_routes.length ?? 0) + (network?.certificates.length ?? 0),
                },
                {
                  id: "pvcs",
                  label: copy.subTabPvcs,
                  count: pvcs.length,
                },
              ] as const
            ).map((sub) => (
              <button
                key={sub.id}
                type="button"
                role="tab"
                aria-selected={netSubTab === sub.id}
                onClick={() => handleNetSubTabSelect(sub.id)}
                className={`inline-flex items-center gap-1.5 rounded-md border px-3 py-1.5 text-xs font-medium transition-colors ${
                  netSubTab === sub.id
                    ? "border-accent/40 bg-accent-soft text-accent"
                    : "border-line bg-panel text-muted hover:text-ink"
                }`}
              >
                <span>{sub.label}</span>
                <span className="font-mono text-[11px] tabular-nums opacity-80">{sub.count}</span>
              </button>
            ))}
          </div>

          {netSubTab === "services" ? (
            <div className="space-y-2">
              <h2 className="text-xs font-semibold text-muted">{copy.servicesHeading}</h2>
              <DataTable
                columns={serviceColumns}
                rows={filteredServices}
                rowKey={(r) => `${r.namespace}:${r.name}`}
                density="compact"
                toolbar={
                  <TableSearchInput
                    value={searchQuery}
                    onChange={handleSearchChange}
                    placeholder={copy.searchServices}
                    clearLabel={copy.close}
                  />
                }
                loading={tabLoading}
                data-testid="k8s-services-table"
              />
            </div>
          ) : null}

          {netSubTab === "routes_tls" ? (
            <div className="space-y-5">
              <div className="space-y-2">
                <h2 className="text-xs font-semibold text-muted">{copy.httpRoutesHeading}</h2>
                {network && !network.gateway_api_available ? (
                  <p className="rounded-lg border border-line bg-panel px-4 py-3 text-xs text-muted">
                    {copy.gatewayUnavailable}
                  </p>
                ) : (
                  <DataTable
                    columns={routeColumns}
                    rows={filteredRoutes}
                    rowKey={(r) => `${r.namespace}:${r.name}`}
                    density="compact"
                    toolbar={
                      <TableSearchInput
                        value={searchQuery}
                        onChange={handleSearchChange}
                        placeholder={copy.searchRoutes}
                        clearLabel={copy.close}
                      />
                    }
                    loading={tabLoading}
                    data-testid="k8s-httproutes-table"
                  />
                )}
              </div>

              <div className="space-y-2">
                <h2 className="text-xs font-semibold text-muted">{copy.certsHeading}</h2>
                {network && !network.cert_manager_available ? (
                  <p className="rounded-lg border border-line bg-panel px-4 py-3 text-xs text-muted">
                    {copy.certManagerUnavailable}
                  </p>
                ) : (
                  <DataTable
                    columns={certColumns}
                    rows={filteredCerts}
                    rowKey={(r) => `${r.namespace}:${r.name}`}
                    density="compact"
                    toolbar={
                      <TableSearchInput
                        value={certSearchQuery}
                        onChange={setCertSearchQuery}
                        placeholder={copy.searchCerts}
                        clearLabel={copy.close}
                      />
                    }
                    loading={tabLoading}
                    data-testid="k8s-certs-table"
                  />
                )}
              </div>
            </div>
          ) : null}

          {netSubTab === "pvcs" ? (
            <div className="space-y-2">
              <h2 className="text-xs font-semibold text-muted">{copy.pvcsHeading}</h2>
              <DataTable
                columns={pvcColumns}
                rows={filteredPvcs}
                rowKey={(r) => `${r.namespace}:${r.name}`}
                density="compact"
                toolbar={
                  <TableSearchInput
                    value={searchQuery}
                    onChange={handleSearchChange}
                    placeholder={copy.searchPvcs}
                    clearLabel={copy.close}
                  />
                }
                loading={tabLoading}
                data-testid="k8s-pvcs-table"
              />
            </div>
          ) : null}
        </div>
      ) : null}

      {tab === "events" ? (
        <DataTable
          columns={eventColumns}
          rows={filteredEvents}
          rowKey={(r) => `${r.namespace}:${r.involved_object}:${r.reason}:${r.last_seen}:${r.count}:${r.message.slice(0, 24)}`}
          density="compact"
          toolbar={eventToolbar}
          loading={tabLoading}
          emptyTitle={copy.emptyEventsTitle}
          onRowClick={(row) => setSelectedEvent(row)}
          data-testid="k8s-events-table"
        />
      ) : null}

      <ManifestSheet
        open={manifestOpen}
        manifest={manifestData}
        loading={manifestLoading}
        error={manifestError}
        onClose={() => setManifestOpen(false)}
      />

      <PodInspectSheet
        pod={podInspect?.pod ?? null}
        tab={podInspect?.tab ?? "logs"}
        target={activeTarget}
        onTabChange={(nextTab) => setPodInspect((prev) => (prev ? { ...prev, tab: nextTab } : prev))}
        onClose={() => {
          setPodInspect(null)
          if (pendingPodParam) {
            updateUrlParams({ clearPod: true })
          }
        }}
      />

      <EventDetailSheet
        event={selectedEvent}
        onClose={() => setSelectedEvent(null)}
        onInspectPod={(ns, podName) => {
          setSelectedEvent(null)
          setSelectedNs(ns)
          setSearchQuery(podName)
          setTab("pods")
          updateUrlParams({ tab: "pods", ns, q: podName })
          const matched = pods.find((p) => p.namespace === ns && p.name === podName)
          if (matched) {
            setPodInspect({ pod: matched, tab: "logs" })
          }
        }}
      />

      <WorkloadLogsSheet
        workload={workloadLogsTarget}
        target={activeTarget}
        onClose={() => setWorkloadLogsTarget(null)}
      />

      <ScaleSheet
        workload={scaleTarget}
        onCancel={() => setScaleTarget(null)}
        onSubmit={(replicas) => {
          if (!scaleTarget) return
          const targetWorkload = scaleTarget
          setScaleTarget(null)
          void previewAction(
            {
              action: "scale",
              namespace: targetWorkload.namespace,
              kind: targetWorkload.kind,
              name: targetWorkload.name,
              replicas,
            },
            targetWorkload.gitops_managed ? targetWorkload.gitops_app ?? targetWorkload.name : null,
          )
        }}
      />

      <ConfirmActionDialog
        open={pendingAction !== null}
        request={confirmRequest}
        pending={actionExecuting}
        error={actionError}
        onConfirm={() => void confirmAction()}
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
