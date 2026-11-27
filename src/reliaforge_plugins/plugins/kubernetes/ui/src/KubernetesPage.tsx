import {
  Badge,
  Button,
  Card,
  CardContent,
  ConfirmActionDialog,
  DataTable,
  PageHeader,
  StatePanel,
  apiFetch,
  useLocale,
  type ConfirmActionRequest,
  type DataTableColumn,
  type PluginPageProps,
} from "@reliaforge/plugin-sdk"
import {
  Activity,
  Boxes,
  Cpu,
  ExternalLink,
  FileCode2,
  Network,
  Play,
  RefreshCw,
  RotateCw,
  Scale,
  Terminal,
  Trash2,
} from "lucide-react"
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { ManifestDrawer, PodExecPanel, PodLogsPanel, ScalePromptModal } from "./PodInspectPanels"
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

function workloadTone(status: string): "success" | "warning" | "danger" | "neutral" {
  if (status === "healthy") return "success"
  if (status === "progressing") return "warning"
  if (status === "degraded") return "danger"
  return "neutral"
}

function podPhaseTone(phase: string): "success" | "warning" | "danger" | "neutral" {
  if (phase === "Running" || phase === "Succeeded") return "success"
  if (phase === "Pending") return "warning"
  if (phase === "Failed" || phase === "CrashLoopBackOff") return "danger"
  return "neutral"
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

  const [logsPod, setLogsPod] = useState<K8sPod | null>(null)
  const [execPod, setExecPod] = useState<K8sPod | null>(null)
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
      setError(err instanceof Error ? err.message : "Action failed")
    } finally {
      setActionExecuting(false)
    }
  }, [copy.auditRecorded, loadClusterHeader, loadTabData, pendingAction])

  const workloadColumns = useMemo<DataTableColumn<K8sWorkload>[]>(
    () => [
      {
        id: "kind",
        header: copy.colKind,
        accessor: (row) => row.kind,
        cell: (row) => <Badge tone="neutral">{row.kind}</Badge>,
      },
      {
        id: "namespace",
        header: copy.colNamespace,
        accessor: (row) => row.namespace,
        cell: (row) => <span className="font-mono text-xs text-muted">{row.namespace}</span>,
      },
      {
        id: "name",
        header: copy.colName,
        accessor: (row) => row.name,
        cell: (row) => <span className="font-semibold text-ink">{row.name}</span>,
      },
      {
        id: "ready",
        header: copy.colReplicas,
        accessor: (row) => row.ready,
        numeric: true,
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
        cell: (row) => <Badge tone={workloadTone(row.status)}>{row.status}</Badge>,
      },
      {
        id: "gitops",
        header: copy.colGitops,
        accessor: (row) => (row.gitops_managed ? row.gitops_app ?? "yes" : ""),
        cell: (row) =>
          row.gitops_managed ? (
            <Badge tone="warning">
              {copy.gitopsManaged}
              {row.gitops_app ? `: ${row.gitops_app}` : ""}
            </Badge>
          ) : (
            <span className="text-xs text-muted">—</span>
          ),
      },
      {
        id: "images",
        header: copy.colImages,
        accessor: (row) => row.images.join(" "),
        cell: (row) => (
          <span className="block max-w-xs truncate font-mono text-[11px] text-muted">
            {row.images[0] ?? "—"}
          </span>
        ),
      },
      {
        id: "actions",
        header: copy.colActions,
        align: "right",
        cell: (row) => (
          <div className="flex flex-wrap items-center justify-end gap-1.5">
            <Button type="button" variant="secondary" size="small" onClick={() => void openManifest(row)}>
              <FileCode2 className="h-3.5 w-3.5" aria-hidden="true" />
              {copy.actionManifest}
            </Button>
            {row.allowed_actions.includes("rollout_restart") ? (
              <Button
                type="button"
                variant="secondary"
                size="small"
                onClick={() =>
                  void previewAction(
                    {
                      action: "rollout_restart",
                      namespace: row.namespace,
                      kind: row.kind,
                      name: row.name,
                    },
                    row.gitops_managed ? row.gitops_app ?? row.name : null,
                  )
                }
              >
                <RotateCw className="h-3.5 w-3.5" aria-hidden="true" />
                {copy.actionRestart}
              </Button>
            ) : null}
            {row.allowed_actions.includes("scale") ? (
              <Button type="button" variant="secondary" size="small" onClick={() => setScaleTarget(row)}>
                <Scale className="h-3.5 w-3.5" aria-hidden="true" />
                {copy.actionScale}
              </Button>
            ) : null}
            {row.allowed_actions.includes("trigger_cronjob") ? (
              <Button
                type="button"
                variant="primary"
                size="small"
                onClick={() =>
                  void previewAction(
                    {
                      action: "trigger_cronjob",
                      namespace: row.namespace,
                      kind: row.kind,
                      name: row.name,
                    },
                    row.gitops_managed ? row.gitops_app ?? row.name : null,
                  )
                }
              >
                <Play className="h-3.5 w-3.5" aria-hidden="true" />
                {copy.actionTrigger}
              </Button>
            ) : null}
          </div>
        ),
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
        cell: (row) => <span className="font-mono text-xs text-muted">{row.namespace}</span>,
      },
      {
        id: "name",
        header: copy.colName,
        accessor: (row) => row.name,
        cell: (row) => <span className="font-mono text-xs font-semibold text-ink">{row.name}</span>,
      },
      {
        id: "phase",
        header: copy.colPhase,
        accessor: (row) => row.phase,
        cell: (row) => <Badge tone={podPhaseTone(row.phase)}>{row.phase}</Badge>,
      },
      {
        id: "ready",
        header: copy.colReplicas,
        accessor: (row) => row.ready,
        numeric: true,
        cell: (row) => <span className="font-mono text-xs tabular-nums text-ink">{row.ready}</span>,
      },
      {
        id: "restarts",
        header: copy.colRestarts,
        accessor: (row) => row.restarts,
        numeric: true,
        cell: (row) => (
          <span className={`font-mono text-xs tabular-nums ${row.restarts > 0 ? "font-semibold text-warning-ink" : "text-muted"}`}>
            {row.restarts}
          </span>
        ),
      },
      {
        id: "node_name",
        header: copy.colNode,
        accessor: (row) => row.node_name,
        cell: (row) => <span className="font-mono text-xs text-muted">{row.node_name}</span>,
      },
      {
        id: "pod_ip",
        header: copy.colIp,
        accessor: (row) => row.pod_ip,
        cell: (row) => <span className="font-mono text-xs tabular-nums text-muted">{row.pod_ip || "—"}</span>,
      },
      {
        id: "actions",
        header: copy.colActions,
        align: "right",
        cell: (row) => (
          <div className="flex flex-wrap items-center justify-end gap-1.5">
            <Button type="button" variant="secondary" size="small" onClick={() => setLogsPod(row)}>
              {copy.actionLogs}
            </Button>
            {row.exec_allowed ? (
              <Button type="button" variant="primary" size="small" onClick={() => setExecPod(row)}>
                <Terminal className="h-3.5 w-3.5" aria-hidden="true" />
                {copy.actionExec}
              </Button>
            ) : null}
            {row.delete_allowed ? (
              <Button
                type="button"
                variant="danger"
                size="small"
                onClick={() =>
                  void previewAction({
                    action: "delete_pod",
                    namespace: row.namespace,
                    kind: "Pod",
                    name: row.name,
                  })
                }
              >
                <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                {copy.actionDelete}
              </Button>
            ) : null}
          </div>
        ),
      },
    ],
    [copy, previewAction],
  )

  const serviceColumns = useMemo<DataTableColumn<K8sService>[]>(
    () => [
      { id: "ns", header: copy.colNamespace, accessor: (r) => r.namespace, cell: (r) => <span className="font-mono text-xs text-muted">{r.namespace}</span> },
      { id: "name", header: copy.colName, accessor: (r) => r.name, cell: (r) => <span className="font-semibold text-ink">{r.name}</span> },
      { id: "type", header: copy.colType, accessor: (r) => r.type, cell: (r) => <Badge tone="neutral">{r.type}</Badge> },
      { id: "ip", header: copy.colClusterIp, accessor: (r) => r.cluster_ip, cell: (r) => <span className="font-mono text-xs tabular-nums">{r.cluster_ip}</span> },
      { id: "ports", header: copy.colPorts, accessor: (r) => r.ports.join(", "), cell: (r) => <span className="font-mono text-xs text-muted">{r.ports.join(", ")}</span> },
    ],
    [copy],
  )

  const routeColumns = useMemo<DataTableColumn<K8sHttpRoute>[]>(
    () => [
      { id: "ns", header: copy.colNamespace, accessor: (r) => r.namespace, cell: (r) => <span className="font-mono text-xs text-muted">{r.namespace}</span> },
      { id: "name", header: copy.colName, accessor: (r) => r.name, cell: (r) => <span className="font-semibold text-ink">{r.name}</span> },
      { id: "hosts", header: copy.colHosts, accessor: (r) => r.hostnames.join(", "), cell: (r) => <span className="font-mono text-xs text-ink">{r.hostnames.join(", ")}</span> },
      { id: "gateways", header: copy.colGateways, accessor: (r) => r.gateways.join(", "), cell: (r) => <span className="font-mono text-xs text-muted">{r.gateways.join(", ")}</span> },
      { id: "accepted", header: copy.colAccepted, accessor: (r) => String(r.accepted), cell: (r) => <Badge tone={r.accepted ? "success" : "danger"}>{String(r.accepted)}</Badge> },
    ],
    [copy],
  )

  const certColumns = useMemo<DataTableColumn<K8sCertificate>[]>(
    () => [
      { id: "ns", header: copy.colNamespace, accessor: (r) => r.namespace, cell: (r) => <span className="font-mono text-xs text-muted">{r.namespace}</span> },
      { id: "name", header: copy.colName, accessor: (r) => r.name, cell: (r) => <span className="font-semibold text-ink">{r.name}</span> },
      { id: "ready", header: copy.colStatus, accessor: (r) => String(r.ready), cell: (r) => <Badge tone={r.ready ? "success" : "warning"}>{r.ready ? copy.nodeReady : copy.nodeNotReady}</Badge> },
      { id: "not_after", header: copy.colExpires, accessor: (r) => r.not_after, cell: (r) => <span className="font-mono text-xs tabular-nums text-muted">{r.not_after}</span> },
    ],
    [copy],
  )

  const pvcColumns = useMemo<DataTableColumn<K8sPvc>[]>(
    () => [
      { id: "ns", header: copy.colNamespace, accessor: (r) => r.namespace, cell: (r) => <span className="font-mono text-xs text-muted">{r.namespace}</span> },
      { id: "name", header: copy.colName, accessor: (r) => r.name, cell: (r) => <span className="font-semibold text-ink">{r.name}</span> },
      { id: "phase", header: copy.colPhase, accessor: (r) => r.phase, cell: (r) => <Badge tone={r.phase === "Bound" ? "success" : "warning"}>{r.phase}</Badge> },
      { id: "cap", header: copy.colCapacity, accessor: (r) => r.capacity, cell: (r) => <span className="font-mono text-xs tabular-nums">{r.capacity}</span> },
      { id: "sc", header: copy.colStorageClass, accessor: (r) => r.storage_class, cell: (r) => <span className="font-mono text-xs text-muted">{r.storage_class}</span> },
    ],
    [copy],
  )

  const eventColumns = useMemo<DataTableColumn<K8sEvent>[]>(
    () => [
      { id: "type", header: copy.colType, accessor: (r) => r.type, cell: (r) => <Badge tone={r.type === "Warning" ? "warning" : "neutral"}>{r.type}</Badge> },
      { id: "reason", header: copy.colReason, accessor: (r) => r.reason, cell: (r) => <span className="font-semibold text-ink">{r.reason}</span> },
      { id: "object", header: copy.colObject, accessor: (r) => r.involved_object, cell: (r) => <span className="font-mono text-xs text-ink">{r.involved_object}</span> },
      { id: "ns", header: copy.colNamespace, accessor: (r) => r.namespace, cell: (r) => <span className="font-mono text-xs text-muted">{r.namespace}</span> },
      { id: "count", header: copy.colCount, accessor: (r) => r.count, numeric: true, cell: (r) => <span className="font-mono text-xs tabular-nums">{r.count}</span> },
      { id: "last", header: copy.colLastSeen, accessor: (r) => r.last_seen, numeric: true, cell: (r) => <span className="font-mono text-xs tabular-nums text-muted">{r.last_seen}</span> },
      { id: "msg", header: copy.colMessage, accessor: (r) => r.message, cell: (r) => <span className="text-xs text-ink">{r.message}</span> },
    ],
    [copy],
  )

  if (loading && !summary) {
    return <StatePanel kind="loading" title={copy.loadingTitle} description={copy.loadingDescription} />
  }

  if (error && !summary) {
    return <StatePanel kind="error" title={copy.errorTitle} description={error} onRetry={loadClusterHeader} />
  }

  if (summary && !summary.configured) {
    return <StatePanel kind="empty" title={copy.unconfiguredTitle} description={copy.unconfiguredDescription} />
  }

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

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow={`${copy.eyebrow} · ${summary?.cluster_name ?? ""}`}
        title={copy.title}
        description={copy.description}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            {summary?.read_only ? <Badge tone="warning">{copy.readOnlyBadge}</Badge> : null}
            {(summary?.links ?? []).map((link) => (
              <a
                key={link.href}
                href={link.href}
                target="_blank"
                rel="noreferrer"
                className="inline-flex h-10 items-center gap-2 rounded-md border border-line bg-panel px-4 text-sm font-medium text-ink transition-colors hover:bg-neutral-soft"
              >
                <ExternalLink className="h-4 w-4" aria-hidden="true" />
                {link.label}
              </a>
            ))}
            <Button
              variant="secondary"
              onClick={() => {
                void loadClusterHeader()
                void loadTabData()
              }}
            >
              <RefreshCw className={`h-4 w-4 ${loading || tabLoading ? "animate-spin" : ""}`} aria-hidden="true" />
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

      <section className="overflow-hidden rounded-lg border border-line bg-panel" data-testid="k8s-counts-bar">
        <div className="grid grid-cols-2 md:grid-cols-4">
          <div className="border-b border-line px-4 py-3.5 odd:border-r md:border-b-0 md:border-r">
            <p className="text-[11px] text-muted">{copy.namespacesCount}</p>
            <p className="mt-1 text-lg font-semibold tabular-nums text-ink">{summary?.counts.namespaces ?? 0}</p>
          </div>
          <div className="border-b border-line px-4 py-3.5 md:border-b-0 md:border-r">
            <p className="text-[11px] text-muted">{copy.podsCount}</p>
            <p className="mt-1 text-lg font-semibold tabular-nums text-ink">
              {summary?.counts.pods_running ?? 0} / {summary?.counts.pods_total ?? 0}
            </p>
          </div>
          <div className="border-r border-line px-4 py-3.5">
            <p className="text-[11px] text-muted">{copy.deploymentsCount}</p>
            <p className="mt-1 text-lg font-semibold tabular-nums text-ink">{summary?.counts.deployments ?? 0}</p>
          </div>
          <div className="px-4 py-3.5">
            <p className="text-[11px] text-muted">{copy.warningsCount}</p>
            <p className={`mt-1 text-lg font-semibold tabular-nums ${(summary?.counts.warning_events ?? 0) > 0 ? "text-warning-ink" : "text-ink"}`}>
              {summary?.counts.warning_events ?? 0}
            </p>
          </div>
        </div>
      </section>

      <section className="grid gap-4 md:grid-cols-2 lg:grid-cols-3" data-testid="k8s-nodes-grid">
        {(summary?.nodes ?? []).map((node) => {
          const cpuPct =
            node.cpu_usage_cores !== null && node.cpu_capacity_cores > 0
              ? (node.cpu_usage_cores / node.cpu_capacity_cores) * 100
              : null
          const memPct =
            node.mem_usage_bytes !== null && node.mem_capacity_bytes > 0
              ? (node.mem_usage_bytes / node.mem_capacity_bytes) * 100
              : null
          return (
            <Card key={node.name}>
              <CardContent className="space-y-3 py-4">
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <div className="flex items-center gap-2">
                      <Cpu className="h-4 w-4 text-accent" aria-hidden="true" />
                      <span className="font-semibold text-ink">{node.name}</span>
                    </div>
                    <p className="mt-0.5 font-mono text-[11px] text-muted">
                      {node.version} · {node.internal_ip}
                    </p>
                  </div>
                  <Badge tone={node.ready ? "success" : "danger"}>
                    {node.ready ? copy.nodeReady : copy.nodeNotReady}
                  </Badge>
                </div>

                <div className="space-y-1.5 text-[11px]">
                  <div className="flex justify-between tabular-nums text-muted">
                    <span>{copy.nodeCpu}</span>
                    <span>
                      {node.cpu_usage_cores !== null && cpuPct !== null
                        ? `${node.cpu_usage_cores.toFixed(2)} / ${node.cpu_capacity_cores.toFixed(1)} cores (${cpuPct.toFixed(0)}%)`
                        : `${copy.noMetrics} / ${node.cpu_capacity_cores.toFixed(1)} cores`}
                    </span>
                  </div>
                  <div className="h-1.5 w-full overflow-hidden rounded-full bg-neutral-soft">
                    <div
                      className="h-full rounded-full bg-accent"
                      style={{ width: `${cpuPct !== null ? Math.min(100, cpuPct) : 0}%` }}
                    />
                  </div>
                  <div className="flex justify-between tabular-nums text-muted">
                    <span>{copy.nodeMem}</span>
                    <span>
                      {node.mem_usage_bytes !== null && memPct !== null
                        ? `${formatGiB(node.mem_usage_bytes)} / ${formatGiB(node.mem_capacity_bytes)} (${memPct.toFixed(0)}%)`
                        : `${copy.noMetrics} / ${formatGiB(node.mem_capacity_bytes)}`}
                    </span>
                  </div>
                  <div className="h-1.5 w-full overflow-hidden rounded-full bg-neutral-soft">
                    <div
                      className="h-full rounded-full bg-accent"
                      style={{ width: `${memPct !== null ? Math.min(100, memPct) : 0}%` }}
                    />
                  </div>
                </div>
              </CardContent>
            </Card>
          )
        })}
      </section>

      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-line pb-2">
        <div className="flex flex-wrap gap-2" role="tablist">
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

        <div className="flex flex-wrap items-center gap-2 text-xs">
          <label className="inline-flex items-center gap-1.5">
            <span className="font-medium text-muted">{copy.namespaceFilter}</span>
            <select
              aria-label={copy.namespaceFilter}
              value={selectedNs}
              onChange={(e) => setSelectedNs(e.target.value)}
              className="rounded-md border border-line bg-panel px-2.5 py-1.5 text-xs text-ink"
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
        <div className="space-y-3">
          <div className="flex items-center gap-2">
            <label className="inline-flex items-center gap-2 text-xs">
              <span className="font-medium text-muted">{copy.kindFilter}</span>
              <select
                aria-label={copy.kindFilter}
                value={kindFilter}
                onChange={(e) => setKindFilter(e.target.value)}
                className="rounded-md border border-line bg-panel px-2.5 py-1.5 text-xs text-ink"
              >
                <option value="">{copy.allKinds}</option>
                {["Deployment", "StatefulSet", "DaemonSet", "CronJob", "Job"].map((k) => (
                  <option key={k} value={k}>
                    {k}
                  </option>
                ))}
              </select>
            </label>
          </div>
          <DataTable
            columns={workloadColumns}
            rows={workloads}
            rowKey={(r) => `${r.kind}:${r.namespace}:${r.name}`}
            searchable
            searchPlaceholder={copy.searchWorkloads}
            loading={tabLoading}
            emptyTitle={copy.emptyWorkloadsTitle}
            emptyDescription={copy.emptyWorkloadsDesc}
            data-testid="k8s-workloads-table"
          />
        </div>
      ) : null}

      {tab === "pods" ? (
        <div className="space-y-4">
          <DataTable
            columns={podColumns}
            rows={pods}
            rowKey={(r) => `${r.namespace}:${r.name}`}
            searchable
            searchPlaceholder={copy.searchPods}
            loading={tabLoading}
            emptyTitle={copy.emptyPodsTitle}
            emptyDescription={copy.emptyPodsDesc}
            data-testid="k8s-pods-table"
          />
          {logsPod ? (
            <PodLogsPanel
              key={`logs-${logsPod.namespace}/${logsPod.name}`}
              pod={logsPod}
              onClose={() => setLogsPod(null)}
            />
          ) : null}
          {execPod ? (
            <PodExecPanel
              key={`exec-${execPod.namespace}/${execPod.name}`}
              pod={execPod}
              onClose={() => setExecPod(null)}
            />
          ) : null}
        </div>
      ) : null}

      {tab === "network" ? (
        <div className="space-y-6">
          <div className="space-y-2">
            <h2 className="text-sm font-semibold text-ink">{copy.servicesHeading}</h2>
            <DataTable
              columns={serviceColumns}
              rows={network?.services ?? []}
              rowKey={(r) => `${r.namespace}:${r.name}`}
              loading={tabLoading}
              data-testid="k8s-services-table"
            />
          </div>

          <div className="space-y-2">
            <h2 className="text-sm font-semibold text-ink">{copy.httpRoutesHeading}</h2>
            {network && !network.gateway_api_available ? (
              <p className="rounded-lg border border-line bg-panel px-4 py-4 text-xs text-muted">
                {copy.gatewayUnavailable}
              </p>
            ) : (
              <DataTable
                columns={routeColumns}
                rows={network?.http_routes ?? []}
                rowKey={(r) => `${r.namespace}:${r.name}`}
                loading={tabLoading}
                data-testid="k8s-httproutes-table"
              />
            )}
          </div>

          <div className="space-y-2">
            <h2 className="text-sm font-semibold text-ink">{copy.certsHeading}</h2>
            {network && !network.cert_manager_available ? (
              <p className="rounded-lg border border-line bg-panel px-4 py-4 text-xs text-muted">
                {copy.certManagerUnavailable}
              </p>
            ) : (
              <DataTable
                columns={certColumns}
                rows={network?.certificates ?? []}
                rowKey={(r) => `${r.namespace}:${r.name}`}
                loading={tabLoading}
                data-testid="k8s-certs-table"
              />
            )}
          </div>

          <div className="space-y-2">
            <h2 className="text-sm font-semibold text-ink">{copy.pvcsHeading}</h2>
            <DataTable
              columns={pvcColumns}
              rows={pvcs}
              rowKey={(r) => `${r.namespace}:${r.name}`}
              loading={tabLoading}
              data-testid="k8s-pvcs-table"
            />
          </div>
        </div>
      ) : null}

      {tab === "events" ? (
        <div className="space-y-3">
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
                className={`rounded px-2.5 py-1 text-xs font-medium ${
                  eventTypeFilter === opt.id ? "bg-accent-soft text-accent" : "text-muted hover:text-ink"
                }`}
              >
                {opt.label}
              </button>
            ))}
          </div>
          <DataTable
            columns={eventColumns}
            rows={events}
            rowKey={(r, ) => `${r.namespace}:${r.involved_object}:${r.reason}:${r.last_seen}`}
            searchable
            loading={tabLoading}
            emptyTitle={copy.emptyEventsTitle}
            emptyDescription={copy.emptyEventsDesc}
            data-testid="k8s-events-table"
          />
        </div>
      ) : null}

      {manifestOpen ? (
        <ManifestDrawer
          manifest={manifestData}
          loading={manifestLoading}
          error={manifestError}
          onClose={() => setManifestOpen(false)}
        />
      ) : null}

      {scaleTarget ? (
        <ScalePromptModal
          workload={scaleTarget}
          onCancel={() => setScaleTarget(null)}
          onSubmit={(replicas) => {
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
      ) : null}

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
