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
  Terminal,
  Trash2,
} from "lucide-react"
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { ManifestSheet, PodInspectSheet, ScaleSheet } from "./PodInspectPanels"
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
  K8sPod,
  K8sPodsResponse,
  K8sPvc,
  K8sService,
  K8sStorageResponse,
  K8sSummaryResponse,
  K8sWorkload,
  K8sWorkloadsResponse,
} from "./types"

type K8sTab = "workloads" | "pods" | "network" | "events"

function formatGiB(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 GiB"
  return `${(bytes / 1024 ** 3).toFixed(1)} GiB`
}

function ratioPct(used: number | null, cap: number): number | null {
  if (used === null || cap <= 0) return null
  return Math.max(0, Math.min(100, (used / cap) * 100))
}

function barToneClass(pct: number | null): string {
  if (pct === null) return "bg-muted/30"
  if (pct >= 90) return "bg-danger"
  if (pct >= 80) return "bg-warning"
  return "bg-accent"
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

export function KubernetesPage(_props: PluginPageProps) {
  const { locale } = useLocale()
  const copy = getK8sCopy(locale)

  const [summary, setSummary] = useState<K8sSummaryResponse | null>(null)
  const [namespaces, setNamespaces] = useState<K8sNamespace[]>([])
  const [selectedNs, setSelectedNs] = useState("")
  const [tab, setTab] = useState<K8sTab>("workloads")
  const [kindFilter, setKindFilter] = useState("")
  const [eventTypeFilter, setEventTypeFilter] = useState("")

  const [workloads, setWorkloads] = useState<K8sWorkload[]>([])
  const [pods, setPods] = useState<K8sPod[]>([])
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

  const [podInspect, setPodInspect] = useState<{ pod: K8sPod; tab: "logs" | "exec" } | null>(null)
  const [scaleTarget, setScaleTarget] = useState<K8sWorkload | null>(null)

  const [pendingAction, setPendingAction] = useState<PendingK8sAction | null>(null)
  const [actionExecuting, setActionExecuting] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)
  const tabRequestIdRef = useRef(0)

  const loadClusterHeader = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const sumRes = await apiFetch<K8sSummaryResponse>("/plugins/kubernetes/summary")
      setSummary(sumRes)
      if (sumRes.configured) {
        const nsRes = await apiFetch<K8sNamespacesResponse>("/plugins/kubernetes/namespaces")
        setNamespaces(nsRes.namespaces)
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : copy.errorFallback)
    } finally {
      setLoading(false)
    }
  }, [copy.errorFallback])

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
          `/plugins/kubernetes/workloads${qs ? `?${qs}` : ""}`,
        )
        if (reqId !== tabRequestIdRef.current) return
        setWorkloads(res.workloads)
      } else if (tab === "pods") {
        const res = await apiFetch<K8sPodsResponse>(
          `/plugins/kubernetes/pods${nsParam ? `?${nsParam}` : ""}`,
        )
        if (reqId !== tabRequestIdRef.current) return
        setPods(res.pods)
      } else if (tab === "network") {
        const [netRes, stRes] = await Promise.all([
          apiFetch<K8sNetworkResponse>(`/plugins/kubernetes/network${nsParam ? `?${nsParam}` : ""}`),
          apiFetch<K8sStorageResponse>(`/plugins/kubernetes/storage${nsParam ? `?${nsParam}` : ""}`),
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
          `/plugins/kubernetes/events?${params.toString()}`,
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
  }, [copy.errorFallback, eventTypeFilter, kindFilter, selectedNs, summary?.configured, tab])

  useEffect(() => {
    void loadClusterHeader()
  }, [loadClusterHeader])

  useEffect(() => {
    void loadTabData()
  }, [loadTabData])

  const openManifest = useCallback(async (workload: K8sWorkload) => {
    setManifestOpen(true)
    setManifestData(null)
    setManifestLoading(true)
    setManifestError(null)
    try {
      const res = await apiFetch<K8sManifestResponse>(
        `/plugins/kubernetes/resources/${encodeURIComponent(workload.kind)}/${encodeURIComponent(workload.namespace)}/${encodeURIComponent(workload.name)}/manifest`,
      )
      setManifestData(res)
    } catch (err) {
      setManifestError(err instanceof Error ? err.message : copy.errorFallback)
    } finally {
      setManifestLoading(false)
    }
  }, [copy.errorFallback])

  const previewAction = useCallback(
    async (
      body: { action: string; namespace: string; kind: string; name: string; replicas?: number },
      gitopsApp?: string | null,
    ) => {
      setActionError(null)
      setError(null)
      try {
        const preview = await apiFetch<ActionPreviewResponse>("/plugins/kubernetes/actions/preview", {
          method: "POST",
          body,
        })
        const argocdWarning = gitopsApp
          ? copy.argocdWarning.replace("{app}", gitopsApp)
          : undefined
        setPendingAction({ preview, argocdWarning })
      } catch (err) {
        setError(err instanceof Error ? err.message : copy.errorFallback)
      }
    },
    [copy.argocdWarning, copy.errorFallback],
  )

  const confirmAction = useCallback(async () => {
    if (!pendingAction) return
    setActionExecuting(true)
    setActionError(null)
    try {
      const result = await apiFetch<ActionExecuteResponse>("/plugins/kubernetes/actions/execute", {
        method: "POST",
        body: { token: pendingAction.preview.token },
      })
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
  }, [copy.auditRecorded, copy.errorFallback, loadClusterHeader, loadTabData, pendingAction])

  const workloadColumns = useMemo<DataTableColumn<K8sWorkload>[]>(
    () => [
      {
        id: "kind",
        header: copy.colKind,
        accessor: (row) => row.kind,
        width: 112,
        nowrap: true,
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
        minWidth: 160,
        truncate: true,
        cell: (row) => <span className="font-semibold text-ink">{row.name}</span>,
      },
      {
        id: "ready",
        header: copy.colReplicas,
        accessor: (row) => row.ready,
        numeric: true,
        align: "right",
        nowrap: true,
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
              to=""
              onClick={(e) => e.stopPropagation()}
              className="inline-flex items-center gap-1 whitespace-nowrap text-xs font-medium text-muted transition-colors hover:text-accent"
            >
              <GitBranch className="h-3 w-3 shrink-0" aria-hidden="true" />
              <span>{row.gitops_app ?? copy.gitopsManaged}</span>
            </PluginLink>
          ) : (
            <span className="text-xs text-muted">—</span>
          ),
      },
      {
        id: "images",
        header: copy.colImages,
        accessor: (row) => row.images.join(" "),
        truncate: true,
        minWidth: 160,
        width: 240,
        hideBelow: "xl",
        cell: (row) => (
          <span className="font-mono text-[11px] text-muted">{row.images[0] ?? "—"}</span>
        ),
      },
      {
        id: "actions",
        header: copy.colActions,
        align: "right",
        sticky: "right",
        nowrap: true,
        cell: (row) => {
          const gitopsApp = row.gitops_managed ? row.gitops_app ?? row.name : null
          const menu: RowActionMenuEntry[] = [
            {
              id: "manifest",
              label: copy.actionManifest,
              icon: <FileCode2 className="h-3.5 w-3.5" aria-hidden="true" />,
              onClick: () => void openManifest(row),
            },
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
        minWidth: 180,
        width: 260,
        truncate: true,
        cell: (row) => <span className="font-mono text-xs font-semibold text-ink">{row.name}</span>,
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
        cell: (row) => <span className="font-mono text-xs tabular-nums text-ink">{row.ready}</span>,
      },
      {
        id: "restarts",
        header: copy.colRestarts,
        accessor: (row) => row.restarts,
        numeric: true,
        align: "right",
        nowrap: true,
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
      { id: "gateways", header: copy.colGateways, accessor: (r) => r.gateways.join(", "), truncate: true, hideBelow: "md", cell: (r) => <span className="font-mono text-xs text-muted">{r.gateways.join(", ")}</span> },
      { id: "accepted", header: copy.colAccepted, accessor: (r) => String(r.accepted), nowrap: true, cell: (r) => <Status value={r.accepted ? "ok" : "error"} label={r.accepted ? "True" : "False"} /> },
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
      { id: "phase", header: copy.colPhase, accessor: (r) => r.phase, nowrap: true, cell: (r) => <Status value={r.phase === "Bound" ? "healthy" : "warning"} label={r.phase} /> },
      { id: "cap", header: copy.colCapacity, accessor: (r) => r.capacity, nowrap: true, numeric: true, cell: (r) => <span className="font-mono text-xs tabular-nums">{r.capacity || "—"}</span> },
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

  if (loading && !summary) {
    return <StatePanel kind="loading" title={copy.loadingTitle} />
  }

  if (error && !summary) {
    return <StatePanel kind="error" title={copy.errorTitle} description={error} onRetry={loadClusterHeader} />
  }

  if (summary && !summary.configured) {
    return <StatePanel kind="empty" title={copy.unconfiguredTitle} description={copy.unconfiguredDescription} />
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
      ? `${singleCpuPct !== null ? `${singleCpuPct.toFixed(0)}%` : copy.noMetrics} · ${singleMemPct !== null ? `${singleMemPct.toFixed(0)}%` : copy.noMetrics}`
      : copy.noMetrics
    : ""

  const workloadToolbar = (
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
  )

  const eventToolbar = (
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
          onClick={() => setEventTypeFilter(opt.id)}
          className={`rounded px-2 py-0.5 text-xs font-medium transition-colors ${
            eventTypeFilter === opt.id ? "bg-accent-soft text-accent" : "text-muted hover:text-ink"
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
          value={
            (summary?.counts.pods_succeeded ?? 0) > 0
              ? `${summary?.counts.pods_running ?? 0} ${copy.podsRunningWord}`
              : `${summary?.counts.pods_running ?? 0} / ${summary?.counts.pods_total ?? 0}`
          }
          detail={
            (summary?.counts.pods_succeeded ?? 0) > 0
              ? `${summary?.counts.pods_succeeded} ${copy.podsSucceededWord}${singleNode ? ` · ${summary?.counts.namespaces ?? 0} ${copy.namespacesCount}` : ""}`
              : singleNode
                ? `${summary?.counts.namespaces ?? 0} ${copy.namespacesCount}`
                : undefined
          }
        />
        <StatTile label={copy.deploymentsCount} value={summary?.counts.deployments ?? 0} />
        <StatTile
          label={copy.warningsCount}
          value={summary?.counts.warning_events ?? 0}
          tone={(summary?.counts.warning_events ?? 0) > 0 ? "warning" : "default"}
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
              { id: "network", label: copy.tabNetStorage, icon: Network },
              { id: "events", label: copy.tabEvents, icon: Activity },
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

        <div className="flex flex-wrap items-center gap-2 pb-1.5 text-xs">
          <label className="inline-flex items-center gap-1.5">
            <span className="font-medium text-muted">{copy.namespaceFilter}</span>
            <select
              aria-label={copy.namespaceFilter}
              value={selectedNs}
              onChange={(e) => setSelectedNs(e.target.value)}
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
      </div>

      {tab === "workloads" ? (
        <DataTable
          columns={workloadColumns}
          rows={workloads}
          rowKey={(r) => `${r.kind}:${r.namespace}:${r.name}`}
          density="compact"
          searchable
          searchPlaceholder={copy.searchWorkloads}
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
          rows={pods}
          rowKey={(r) => `${r.namespace}:${r.name}`}
          density="compact"
          searchable
          searchPlaceholder={copy.searchPods}
          loading={tabLoading}
          emptyTitle={copy.emptyPodsTitle}
          onRowClick={(row) => setPodInspect({ pod: row, tab: "logs" })}
          data-testid="k8s-pods-table"
        />
      ) : null}

      {tab === "network" ? (
        <div className="space-y-5">
          <div className="space-y-2">
            <h2 className="text-xs font-semibold text-muted">{copy.servicesHeading}</h2>
            <DataTable
              columns={serviceColumns}
              rows={network?.services ?? []}
              rowKey={(r) => `${r.namespace}:${r.name}`}
              density="compact"
              loading={tabLoading}
              data-testid="k8s-services-table"
            />
          </div>

          <div className="space-y-2">
            <h2 className="text-xs font-semibold text-muted">{copy.httpRoutesHeading}</h2>
            {network && !network.gateway_api_available ? (
              <p className="rounded-lg border border-line bg-panel px-4 py-3 text-xs text-muted">
                {copy.gatewayUnavailable}
              </p>
            ) : (
              <DataTable
                columns={routeColumns}
                rows={network?.http_routes ?? []}
                rowKey={(r) => `${r.namespace}:${r.name}`}
                density="compact"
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
                rows={network?.certificates ?? []}
                rowKey={(r) => `${r.namespace}:${r.name}`}
                density="compact"
                loading={tabLoading}
                data-testid="k8s-certs-table"
              />
            )}
          </div>

          <div className="space-y-2">
            <h2 className="text-xs font-semibold text-muted">{copy.pvcsHeading}</h2>
            <DataTable
              columns={pvcColumns}
              rows={pvcs}
              rowKey={(r) => `${r.namespace}:${r.name}`}
              density="compact"
              loading={tabLoading}
              data-testid="k8s-pvcs-table"
            />
          </div>
        </div>
      ) : null}

      {tab === "events" ? (
        <DataTable
          columns={eventColumns}
          rows={events}
          rowKey={(r) => `${r.namespace}:${r.involved_object}:${r.reason}:${r.last_seen}`}
          density="compact"
          searchable
          toolbar={eventToolbar}
          loading={tabLoading}
          emptyTitle={copy.emptyEventsTitle}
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
        onTabChange={(nextTab) => setPodInspect((prev) => (prev ? { ...prev, tab: nextTab } : prev))}
        onClose={() => setPodInspect(null)}
      />

      <ScaleSheet
        workload={scaleTarget}
        onCancel={() => setScaleTarget(null)}
        onSubmit={(replicas) => {
          if (!scaleTarget) return
          const target = scaleTarget
          setScaleTarget(null)
          void previewAction(
            {
              action: "scale",
              namespace: target.namespace,
              kind: target.kind,
              name: target.name,
              replicas,
            },
            target.gitops_managed ? target.gitops_app ?? target.name : null,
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
