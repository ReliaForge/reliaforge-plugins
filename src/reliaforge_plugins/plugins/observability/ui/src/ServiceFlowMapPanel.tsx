import { Badge, Button, Card, CardContent, CardHeader, StatePanel } from "@reliaforge/plugin-sdk"
import { Activity, AlertTriangle, ArrowRight, FileText, GitBranch, Search, ShieldAlert, X } from "lucide-react"
import { useMemo, useState } from "react"
import { TracesPanel } from "./TracesPanel"
import type { ObservabilityCopy } from "./i18n"
import type {
  FlowEdgeHealth,
  FlowMapEdge,
  FlowMapNode,
  FlowNodeRole,
  FlowRecord,
  FlowVerdictFilter,
  ServiceFlowMapResponse,
  TraceSearchResponse,
  TraceStatusFilter,
  TraceTimeRange,
} from "./types"

type InspectorTab = "flows" | "logs" | "traces"

export interface ServiceFlowMapPanelProps {
  copy: ObservabilityCopy
  flowMap: ServiceFlowMapResponse | null
  loading: boolean
  error: string | null
  namespaceFilter: string
  verdictFilter: FlowVerdictFilter
  hideSystemNoise: boolean
  onNamespaceChange: (ns: string) => void
  onVerdictFilterChange: (verdict: FlowVerdictFilter) => void
  onHideSystemNoiseChange: (hide: boolean) => void
  onRetry: () => void
  onJumpToLogs: (params: { namespace?: string; app?: string; pod?: string }) => void
  tempoConfigured: boolean
  traceServices: string[]
  traceServiceFilter: string
  traceStatusFilter: TraceStatusFilter
  traceMinDurationMs: string
  traceRangeFilter: TraceTimeRange
  directTraceId: string
  tracesData: TraceSearchResponse | null
  tracesLoading: boolean
  tracesError: string | null
  onTraceServiceChange: (v: string) => void
  onTraceStatusChange: (v: TraceStatusFilter) => void
  onTraceMinDurationChange: (v: string) => void
  onTraceRangeChange: (v: TraceTimeRange) => void
  onDirectTraceIdChange: (v: string) => void
  onSearchTraces: (overrideService?: string) => void
  onInspectTrace: (traceId: string) => void
}

const GRAPH_WIDTH = 980
const NODE_W = 224
const NODE_H = 88
const NODE_GAP_Y = 20
const HEADER_TOP = 42
const BOTTOM_PAD = 24

const COL_INDEX: Record<FlowNodeRole, number> = {
  ingress: 0,
  service: 1,
  external: 2,
}

const COL_X: Record<FlowNodeRole, number> = {
  ingress: 24,
  service: 378,
  external: 732,
}

interface PositionedNode {
  node: FlowMapNode
  x: number
  y: number
  cx: number
  cy: number
  colIdx: number
}

interface ComputedEdgeGeometry {
  edge: FlowMapEdge
  path: string
  labelX: number
  labelY: number
}

interface LogJumpTarget {
  key: string
  namespace: string
  app?: string
  pod?: string
  label: string
}

function formatFlowTimestamp(raw: string): string {
  if (!raw) return "—"
  const parsed = new Date(raw)
  if (Number.isNaN(parsed.getTime())) return raw
  const h = String(parsed.getHours()).padStart(2, "0")
  const m = String(parsed.getMinutes()).padStart(2, "0")
  const s = String(parsed.getSeconds()).padStart(2, "0")
  const ms = String(parsed.getMilliseconds()).padStart(3, "0")
  return `${h}:${m}:${s}.${ms}`
}

function cubicPoint(p0: number, p1: number, p2: number, p3: number, t: number): number {
  const u = 1 - t
  return u * u * u * p0 + 3 * u * u * t * p1 + 3 * u * t * t * p2 + t * t * t * p3
}

function nodeMatchesQuery(node: FlowMapNode, q: string): boolean {
  const hay = [
    node.label,
    node.namespace,
    node.workload ?? "",
    node.ports.join(" "),
    node.pod_names.join(" "),
  ]
    .join(" ")
    .toLowerCase()
  return hay.includes(q)
}

function edgeMatchesQuery(edge: FlowMapEdge, q: string): boolean {
  const hay = [
    edge.source,
    edge.target,
    edge.protocol,
    edge.top_drop_reason ?? "",
    edge.ports.join(" "),
    edge.l7_protocols.join(" "),
  ]
    .join(" ")
    .toLowerCase()
  return hay.includes(q)
}

function flowMatchesQuery(flow: FlowRecord, q: string): boolean {
  const hay = [
    flow.source_label,
    flow.source_namespace,
    flow.source_pod ?? "",
    flow.dest_label,
    flow.dest_namespace,
    flow.dest_pod ?? "",
    flow.dest_port !== null ? String(flow.dest_port) : "",
    flow.protocol,
    flow.verdict,
    flow.drop_reason ?? "",
    flow.l7_summary ?? "",
  ]
    .join(" ")
    .toLowerCase()
  return hay.includes(q)
}

function nodeHealthDotClass(node: FlowMapNode): string {
  if (node.dropped > 0) return "bg-danger"
  if (node.error > 0 || node.anomalies > 0) return "bg-warning"
  return "bg-success"
}

function edgeColorClass(health: FlowEdgeHealth): string {
  if (health === "dropped") return "text-danger"
  if (health === "warning") return "text-warning"
  return "text-success"
}

function edgePillToneClass(health: FlowEdgeHealth, selected: boolean): string {
  if (health === "dropped") {
    return selected
      ? "border-danger bg-danger text-danger-button-ink"
      : "border-danger/50 bg-danger-soft text-danger-ink"
  }
  if (health === "warning") {
    return selected
      ? "border-warning bg-warning text-ink"
      : "border-warning/50 bg-warning-soft text-warning-ink"
  }
  return selected
    ? "border-success bg-success text-inverse-ink"
    : "border-line bg-panel text-ink"
}

function verdictBadgeClass(verdict: string, isAnomaly: boolean): string {
  const norm = verdict.trim().toUpperCase()
  if (norm === "DROPPED" || norm === "ERROR") {
    return "border-danger/40 bg-danger-soft text-danger-ink"
  }
  if (isAnomaly) {
    return "border-warning/40 bg-warning-soft text-warning-ink"
  }
  if (norm === "FORWARDED" || norm === "TRACED" || norm === "TRANSLATED") {
    return "border-success/40 bg-success-soft text-success-ink"
  }
  return "border-line bg-panel-inset text-muted"
}

function sortNodesForColumn(nodes: readonly FlowMapNode[]): FlowMapNode[] {
  return [...nodes].sort((a, b) => {
    if (b.anomalies !== a.anomalies) return b.anomalies - a.anomalies
    if (b.total_flows !== a.total_flows) return b.total_flows - a.total_flows
    return a.label.localeCompare(b.label)
  })
}

function buildGraphLayout(
  nodes: readonly FlowMapNode[],
  edges: readonly FlowMapEdge[],
): {
  positions: Map<string, PositionedNode>
  geometries: ComputedEdgeGeometry[]
  graphHeight: number
} {
  const byRole: Record<FlowNodeRole, FlowMapNode[]> = {
    ingress: [],
    service: [],
    external: [],
  }
  for (const node of nodes) {
    byRole[node.role].push(node)
  }

  const positions = new Map<string, PositionedNode>()
  let maxRows = 1
  for (const role of ["ingress", "service", "external"] as const) {
    const sorted = sortNodesForColumn(byRole[role])
    maxRows = Math.max(maxRows, sorted.length)
    sorted.forEach((node, idx) => {
      const x = COL_X[role]
      const y = HEADER_TOP + idx * (NODE_H + NODE_GAP_Y)
      positions.set(node.id, {
        node,
        x,
        y,
        cx: x + NODE_W / 2,
        cy: y + NODE_H / 2,
        colIdx: COL_INDEX[role],
      })
    })
  }

  const graphHeight = Math.max(248, HEADER_TOP + maxRows * (NODE_H + NODE_GAP_Y) - NODE_GAP_Y + BOTTOM_PAD)
  const geometries: ComputedEdgeGeometry[] = []
  let sameColCounter = 0

  edges.forEach((edge, idx) => {
    const src = positions.get(edge.source)
    const dst = positions.get(edge.target)
    if (!src || !dst) return

    if (src.node.id === dst.node.id) {
      const xStart = src.x + NODE_W
      const yStart = src.cy - 14
      const yEnd = src.cy + 14
      const cx = xStart + 52
      const cy1 = src.cy - 44
      const cy2 = src.cy + 44
      geometries.push({
        edge,
        path: `M ${xStart} ${yStart} C ${cx} ${cy1}, ${cx} ${cy2}, ${xStart} ${yEnd}`,
        labelX: cubicPoint(xStart, cx, cx, xStart, 0.5),
        labelY: cubicPoint(yStart, cy1, cy2, yEnd, 0.5),
      })
      return
    }

    const tLabel = 0.42 + (idx % 3) * 0.08
    if (src.colIdx < dst.colIdx) {
      const x1 = src.x + NODE_W
      const y1 = src.cy
      const x2 = dst.x
      const y2 = dst.cy
      const dx = Math.max(52, (x2 - x1) * 0.48)
      const cx1 = x1 + dx
      const cx2 = x2 - dx
      geometries.push({
        edge,
        path: `M ${x1} ${y1} C ${cx1} ${y1}, ${cx2} ${y2}, ${x2} ${y2}`,
        labelX: cubicPoint(x1, cx1, cx2, x2, tLabel),
        labelY: cubicPoint(y1, y1, y2, y2, tLabel),
      })
      return
    }

    if (src.colIdx > dst.colIdx) {
      const x1 = src.x
      const y1 = src.cy + 12
      const x2 = dst.x + NODE_W
      const y2 = dst.cy + 12
      const dx = Math.max(52, (x1 - x2) * 0.48)
      const cx1 = x1 - dx
      const cx2 = x2 + dx
      const cy1 = y1 + 26
      const cy2 = y2 + 26
      geometries.push({
        edge,
        path: `M ${x1} ${y1} C ${cx1} ${cy1}, ${cx2} ${cy2}, ${x2} ${y2}`,
        labelX: cubicPoint(x1, cx1, cx2, x2, tLabel),
        labelY: cubicPoint(y1, cy1, cy2, y2, tLabel),
      })
      return
    }

    const laneOffset = 46 + (sameColCounter % 3) * 18
    sameColCounter += 1
    const curveLeft = src.node.role === "external"
    const x1 = curveLeft ? src.x : src.x + NODE_W
    const x2 = curveLeft ? dst.x : dst.x + NODE_W
    const y1 = src.cy
    const y2 = dst.cy
    const cx1 = curveLeft ? x1 - laneOffset : x1 + laneOffset
    const cx2 = curveLeft ? x2 - laneOffset : x2 + laneOffset
    geometries.push({
      edge,
      path: `M ${x1} ${y1} C ${cx1} ${y1}, ${cx2} ${y2}, ${x2} ${y2}`,
      labelX: cubicPoint(x1, cx1, cx2, x2, 0.5),
      labelY: cubicPoint(y1, y1, y2, y2, 0.5),
    })
  })

  return { positions, geometries, graphHeight }
}

function matchTempoService(node: FlowMapNode, services: readonly string[]): string {
  const candidates = [node.workload, node.label].filter((v): v is string => Boolean(v && v.trim()))
  for (const cand of candidates) {
    const exact = services.find((svc) => svc === cand)
    if (exact) return exact
    const partial = services.find((svc) => svc.includes(cand) || cand.includes(svc))
    if (partial) return partial
  }
  return candidates[0] ?? ""
}

function collectLogJumpTargets(
  selectedNode: FlowMapNode | null,
  selectedEdge: FlowMapEdge | null,
  visibleNodes: readonly FlowMapNode[],
  filteredFlows: readonly FlowRecord[],
  copy: ObservabilityCopy,
): LogJumpTarget[] {
  const targets: LogJumpTarget[] = []
  const seen = new Set<string>()
  const pushTarget = (target: LogJumpTarget) => {
    if (seen.has(target.key)) return
    seen.add(target.key)
    targets.push(target)
  }

  if (selectedNode) {
    const app = selectedNode.workload || selectedNode.label
    if (selectedNode.namespace || app) {
      pushTarget({
        key: `svc:${selectedNode.namespace}:${app}`,
        namespace: selectedNode.namespace,
        app,
        label: `${copy.flowOpenServiceLogs}: ${selectedNode.namespace ? `${selectedNode.namespace}/` : ""}${app}`,
      })
    }
    for (const pod of selectedNode.pod_names) {
      pushTarget({
        key: `pod:${selectedNode.namespace}:${pod}`,
        namespace: selectedNode.namespace,
        pod,
        label: `${selectedNode.namespace ? `${selectedNode.namespace}/` : ""}${pod}`,
      })
    }
  }

  for (const flow of filteredFlows) {
    if (flow.source_pod && (!selectedNode || flow.source_id === selectedNode.id || selectedEdge)) {
      pushTarget({
        key: `pod:${flow.source_namespace}:${flow.source_pod}`,
        namespace: flow.source_namespace,
        pod: flow.source_pod,
        label: `${flow.source_namespace ? `${flow.source_namespace}/` : ""}${flow.source_pod}`,
      })
    }
    if (flow.dest_pod && (!selectedNode || flow.dest_id === selectedNode.id || selectedEdge)) {
      pushTarget({
        key: `pod:${flow.dest_namespace}:${flow.dest_pod}`,
        namespace: flow.dest_namespace,
        pod: flow.dest_pod,
        label: `${flow.dest_namespace ? `${flow.dest_namespace}/` : ""}${flow.dest_pod}`,
      })
    }
    if (targets.length >= 16) break
  }

  if (!selectedNode && !selectedEdge && targets.length === 0) {
    for (const node of visibleNodes) {
      if (node.role !== "service") continue
      const app = node.workload || node.label
      pushTarget({
        key: `svc:${node.namespace}:${app}`,
        namespace: node.namespace,
        app,
        label: `${node.namespace ? `${node.namespace}/` : ""}${app}`,
      })
      for (const pod of node.pod_names) {
        pushTarget({
          key: `pod:${node.namespace}:${pod}`,
          namespace: node.namespace,
          pod,
          label: `${node.namespace ? `${node.namespace}/` : ""}${pod}`,
        })
      }
      if (targets.length >= 16) break
    }
  }

  return targets
}

export function ServiceFlowMapPanel({
  copy,
  flowMap,
  loading,
  error,
  namespaceFilter,
  verdictFilter,
  hideSystemNoise,
  onNamespaceChange,
  onVerdictFilterChange,
  onHideSystemNoiseChange,
  onRetry,
  onJumpToLogs,
  tempoConfigured,
  traceServices,
  traceServiceFilter,
  traceStatusFilter,
  traceMinDurationMs,
  traceRangeFilter,
  directTraceId,
  tracesData,
  tracesLoading,
  tracesError,
  onTraceServiceChange,
  onTraceStatusChange,
  onTraceMinDurationChange,
  onTraceRangeChange,
  onDirectTraceIdChange,
  onSearchTraces,
  onInspectTrace,
}: ServiceFlowMapPanelProps) {
  const [searchQuery, setSearchQuery] = useState("")
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null)
  const [selectedEdgeId, setSelectedEdgeId] = useState<string | null>(null)
  const [inspectorTab, setInspectorTab] = useState<InspectorTab>("flows")

  const allNodes = useMemo(() => flowMap?.nodes ?? [], [flowMap?.nodes])
  const allEdges = useMemo(() => flowMap?.edges ?? [], [flowMap?.edges])
  const allFlows = useMemo(() => flowMap?.recent_flows ?? [], [flowMap?.recent_flows])

  const normalizedSearch = searchQuery.trim().toLowerCase()

  const { visibleNodes, visibleEdges } = useMemo(() => {
    if (!normalizedSearch) {
      return { visibleNodes: allNodes, visibleEdges: allEdges }
    }
    const directNodeIds = new Set(
      allNodes.filter((n) => nodeMatchesQuery(n, normalizedSearch)).map((n) => n.id),
    )
    const matchingEdges = allEdges.filter(
      (e) =>
        edgeMatchesQuery(e, normalizedSearch)
        || directNodeIds.has(e.source)
        || directNodeIds.has(e.target),
    )
    const keepNodeIds = new Set(directNodeIds)
    for (const edge of matchingEdges) {
      keepNodeIds.add(edge.source)
      keepNodeIds.add(edge.target)
    }
    return {
      visibleNodes: allNodes.filter((n) => keepNodeIds.has(n.id)),
      visibleEdges: matchingEdges.filter((e) => keepNodeIds.has(e.source) && keepNodeIds.has(e.target)),
    }
  }, [allEdges, allNodes, normalizedSearch])

  const selectedNode = useMemo(
    () => visibleNodes.find((n) => n.id === selectedNodeId) ?? null,
    [selectedNodeId, visibleNodes],
  )
  const selectedEdge = useMemo(
    () => visibleEdges.find((e) => e.id === selectedEdgeId) ?? null,
    [selectedEdgeId, visibleEdges],
  )

  const highlightedNodeIds = useMemo(() => {
    if (selectedEdge) return new Set([selectedEdge.source, selectedEdge.target])
    if (selectedNode) {
      const set = new Set([selectedNode.id])
      for (const edge of visibleEdges) {
        if (edge.source === selectedNode.id) set.add(edge.target)
        if (edge.target === selectedNode.id) set.add(edge.source)
      }
      return set
    }
    return null
  }, [selectedEdge, selectedNode, visibleEdges])

  const highlightedEdgeIds = useMemo(() => {
    if (selectedEdge) return new Set([selectedEdge.id])
    if (selectedNode) {
      return new Set(
        visibleEdges
          .filter((e) => e.source === selectedNode.id || e.target === selectedNode.id)
          .map((e) => e.id),
      )
    }
    return null
  }, [selectedEdge, selectedNode, visibleEdges])

  const { positions, geometries, graphHeight } = useMemo(
    () => buildGraphLayout(visibleNodes, visibleEdges),
    [visibleEdges, visibleNodes],
  )

  const filteredFlows = useMemo(() => {
    return allFlows.filter((flow) => {
      if (selectedNode) {
        if (flow.source_id !== selectedNode.id && flow.dest_id !== selectedNode.id) return false
      } else if (selectedEdge) {
        if (flow.source_id !== selectedEdge.source || flow.dest_id !== selectedEdge.target) {
          return false
        }
      }
      if (normalizedSearch && !flowMatchesQuery(flow, normalizedSearch)) {
        return false
      }
      return true
    })
  }, [allFlows, normalizedSearch, selectedEdge, selectedNode])

  const logJumpTargets = useMemo(
    () => collectLogJumpTargets(selectedNode, selectedEdge, visibleNodes, filteredFlows, copy),
    [copy, filteredFlows, selectedEdge, selectedNode, visibleNodes],
  )

  const nodeLabelById = useMemo(() => {
    const map = new Map<string, string>()
    for (const n of allNodes) map.set(n.id, n.label)
    return map
  }, [allNodes])

  const handleSelectNode = (node: FlowMapNode) => {
    const nextId = selectedNodeId === node.id ? null : node.id
    setSelectedNodeId(nextId)
    setSelectedEdgeId(null)
    if (nextId && tempoConfigured) {
      const matched = matchTempoService(node, traceServices)
      if (matched) {
        onTraceServiceChange(matched)
        if (inspectorTab === "traces") {
          onSearchTraces(matched)
        }
      }
    }
  }

  const handleSelectEdge = (edge: FlowMapEdge) => {
    const nextId = selectedEdgeId === edge.id ? null : edge.id
    setSelectedEdgeId(nextId)
    setSelectedNodeId(null)
  }

  const handleSwitchInspectorTab = (nextTab: InspectorTab) => {
    setInspectorTab(nextTab)
    if (nextTab === "traces" && tempoConfigured && selectedNode) {
      const matched = matchTempoService(selectedNode, traceServices)
      if (matched) {
        onTraceServiceChange(matched)
        onSearchTraces(matched)
      }
    }
  }

  const source = flowMap?.source ?? "none"
  const sourceBadgeLabel =
    source === "hubble"
      ? copy.flowSourceHubble
      : source === "k8s_tempo"
        ? copy.flowSourceK8sTempo
        : copy.flowSourceNone
  const sourceBadgeTone =
    source === "hubble" ? "success" : source === "k8s_tempo" ? "info" : "neutral"

  const namespaceOptions = useMemo(() => {
    const base = flowMap?.namespaces ?? []
    if (namespaceFilter && !base.includes(namespaceFilter)) {
      return [namespaceFilter, ...base]
    }
    return base
  }, [flowMap?.namespaces, namespaceFilter])

  const isUnconfigured = Boolean(!loading && flowMap && !flowMap.configured && allNodes.length === 0)
  const displayError = error ?? flowMap?.error ?? null
  const summary = flowMap?.summary

  return (
    <div data-testid="service-flow-map-panel" className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-line bg-panel p-2.5 shadow-panel">
        <div className="flex w-full min-w-0 flex-wrap items-center gap-2 xl:w-auto xl:flex-1">
          <div className="inline-flex h-8 items-center gap-1.5 rounded-md border border-line bg-panel-inset px-2 text-xs">
            <span className="shrink-0 text-[11px] text-muted">{copy.labelNamespace}</span>
            <select
              aria-label={copy.labelNamespace}
              data-testid="flow-namespace-select"
              value={namespaceFilter}
              onChange={(e) => {
                setSelectedNodeId(null)
                setSelectedEdgeId(null)
                onNamespaceChange(e.target.value)
              }}
              className="max-w-[10rem] bg-transparent text-xs text-ink focus:outline-none"
            >
              <option value="">{copy.allValues}</option>
              {namespaceOptions.map((ns) => (
                <option key={ns} value={ns}>
                  {ns}
                </option>
              ))}
            </select>
          </div>

          <button
            type="button"
            aria-pressed={hideSystemNoise}
            data-testid="flow-hide-noise-pill"
            onClick={() => onHideSystemNoiseChange(!hideSystemNoise)}
            className={`inline-flex h-8 items-center gap-1.5 rounded-md border px-2.5 text-xs font-medium transition-colors ${
              hideSystemNoise
                ? "border-accent bg-accent-soft text-accent"
                : "border-line bg-panel-inset text-muted hover:text-ink"
            }`}
          >
            <span>{copy.flowMapHideNoise}</span>
            {hideSystemNoise && summary && summary.hidden_noise_flows > 0 ? (
              <span className="rounded bg-panel px-1 py-0.2 font-mono text-[10px] tabular-nums text-muted">
                {summary.hidden_noise_flows}
              </span>
            ) : null}
          </button>

          <button
            type="button"
            aria-pressed={verdictFilter === "anomaly"}
            data-testid="flow-anomalies-pill"
            onClick={() => onVerdictFilterChange(verdictFilter === "anomaly" ? "all" : "anomaly")}
            className={`inline-flex h-8 items-center gap-1.5 rounded-md border px-2.5 text-xs font-medium transition-colors ${
              verdictFilter === "anomaly"
                ? "border-danger/50 bg-danger-soft text-danger-ink"
                : "border-line bg-panel-inset text-muted hover:text-ink"
            }`}
          >
            <ShieldAlert className="h-3.5 w-3.5" aria-hidden="true" />
            <span>{copy.flowMapAnomaliesOnly}</span>
          </button>

          <div className="inline-flex h-8 w-full min-w-0 items-center gap-1.5 rounded-md border border-line bg-panel-inset px-2.5 text-xs sm:w-56 sm:min-w-[180px] sm:flex-none">
            <Search className="h-3.5 w-3.5 shrink-0 text-muted" aria-hidden="true" />
            <input
              type="search"
              data-testid="flow-search-input"
              aria-label={copy.flowMapSearchPlaceholder}
              placeholder={copy.flowMapSearchPlaceholder}
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              className="min-w-0 w-full bg-transparent text-xs text-ink placeholder:text-muted focus:outline-none"
            />
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {summary ? (
            <div className="hidden items-center gap-2 text-[11px] tabular-nums text-muted xl:flex">
              <span>
                {copy.flowSummaryServices}: <strong className="text-ink">{summary.services_count}</strong>
              </span>
              <span>·</span>
              <span>
                {copy.flowSummaryFlows}: <strong className="text-ink">{summary.total_flows}</strong>
              </span>
              {summary.anomalies > 0 ? (
                <>
                  <span>·</span>
                  <span className="text-danger-ink">
                    {copy.flowSummaryAnomalies}: <strong>{summary.anomalies}</strong>
                  </span>
                </>
              ) : null}
            </div>
          ) : null}
          <Badge tone={sourceBadgeTone} data-testid="flow-source-badge">
            {sourceBadgeLabel}
          </Badge>
        </div>
      </div>

      {displayError ? (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-danger/25 bg-danger-soft px-3.5 py-2 text-xs text-danger-ink"
        >
          <span>{displayError}</span>
          <Button type="button" variant="secondary" size="small" onClick={onRetry}>
            {copy.flowRetry}
          </Button>
        </div>
      ) : null}

      {isUnconfigured ? (
        <StatePanel
          kind="empty"
          title={copy.flowUnconfiguredTitle}
          description={copy.flowUnconfiguredDesc}
        />
      ) : (
        <Card className="overflow-hidden border-line bg-panel shadow-panel">
          <CardHeader className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-4 py-2.5">
            <div className="flex items-center gap-2">
              <GitBranch className="h-4 w-4 text-accent" aria-hidden="true" />
              <h2 className="text-sm font-semibold text-ink">{copy.flowMapHeading}</h2>
            </div>
            {(selectedNode || selectedEdge) ? (
              <Button
                type="button"
                variant="ghost"
                size="small"
                onClick={() => {
                  setSelectedNodeId(null)
                  setSelectedEdgeId(null)
                }}
              >
                <X className="h-3.5 w-3.5" aria-hidden="true" />
                {copy.flowClearSelection}
              </Button>
            ) : null}
          </CardHeader>

          <CardContent className="p-0">
            {loading && !flowMap ? (
              <div className="px-4 py-10 text-center text-xs text-muted">{copy.loadingTitle}</div>
            ) : visibleNodes.length === 0 ? (
              <div className="px-4 py-10 text-center text-xs text-muted">{copy.flowEmptyGraph}</div>
            ) : (
              <div
                data-testid="flow-graph-container"
                className="max-h-[540px] w-full overflow-auto bg-panel-inset/40"
              >
                <div className="mx-auto relative" style={{ width: GRAPH_WIDTH, height: graphHeight }}>
                  {(
                    [
                      { role: "ingress" as const, title: copy.flowTierIngress },
                      { role: "service" as const, title: copy.flowTierService },
                      { role: "external" as const, title: copy.flowTierExternal },
                    ] as const
                  ).map((col) => (
                    <div
                      key={col.role}
                      style={{ left: COL_X[col.role], top: 10, width: NODE_W }}
                      className="pointer-events-none absolute truncate text-[11px] font-semibold uppercase tracking-wide text-muted"
                    >
                      {col.title}
                    </div>
                  ))}

                  <svg
                    width={GRAPH_WIDTH}
                    height={graphHeight}
                    viewBox={`0 0 ${GRAPH_WIDTH} ${graphHeight}`}
                    className="pointer-events-none absolute inset-0"
                    aria-hidden="true"
                  >
                    <defs>
                      {(
                        [
                          { id: "healthy", cls: "text-success" },
                          { id: "warning", cls: "text-warning" },
                          { id: "dropped", cls: "text-danger" },
                        ] as const
                      ).map((marker) => (
                        <marker
                          key={marker.id}
                          id={`flow-arrow-${marker.id}`}
                          viewBox="0 0 10 10"
                          refX="8"
                          refY="5"
                          markerWidth="6"
                          markerHeight="6"
                          orient="auto-start-reverse"
                          className={marker.cls}
                        >
                          <path d="M 0 1.5 L 8 5 L 0 8.5 z" fill="currentColor" />
                        </marker>
                      ))}
                    </defs>

                    {geometries.map(({ edge, path }) => {
                      const isEdgeSelected = selectedEdgeId === edge.id
                      const isHighlighted = !highlightedEdgeIds || highlightedEdgeIds.has(edge.id)
                      const strokeWidth = isEdgeSelected ? 3 : highlightedEdgeIds && isHighlighted ? 2.5 : 1.75
                      const opacity = isHighlighted ? 0.92 : 0.2
                      return (
                        <path
                          key={edge.id}
                          data-testid={`flow-edge-path-${edge.id}`}
                          d={path}
                          fill="none"
                          stroke="currentColor"
                          strokeWidth={strokeWidth}
                          strokeOpacity={opacity}
                          strokeDasharray={edge.health === "dropped" ? "6 4" : undefined}
                          strokeLinecap="round"
                          markerEnd={`url(#flow-arrow-${edge.health})`}
                          className={edgeColorClass(edge.health)}
                        />
                      )
                    })}
                  </svg>

                  {geometries.map(({ edge, labelX, labelY }) => {
                    const isEdgeSelected = selectedEdgeId === edge.id
                    const isHighlighted = !highlightedEdgeIds || highlightedEdgeIds.has(edge.id)
                    const srcName = nodeLabelById.get(edge.source) ?? edge.source
                    const dstName = nodeLabelById.get(edge.target) ?? edge.target
                    return (
                      <button
                        key={`pill-${edge.id}`}
                        type="button"
                        data-testid={`flow-edge-pill-${edge.id}`}
                        aria-pressed={isEdgeSelected}
                        aria-label={`${srcName} -> ${dstName} (${edge.total_flows})`}
                        title={edge.top_drop_reason || `${edge.protocol} · ${edge.total_flows}`}
                        onClick={() => handleSelectEdge(edge)}
                        style={{
                          left: labelX,
                          top: labelY,
                          transform: "translate(-50%, -50%)",
                        }}
                        className={`absolute z-10 inline-flex items-center gap-1 rounded-full border px-2 py-0.5 font-mono text-[10px] font-semibold tabular-nums shadow-sm transition-opacity focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent ${edgePillToneClass(edge.health, isEdgeSelected)} ${
                          isHighlighted ? "opacity-100" : "opacity-30 hover:opacity-80"
                        }`}
                      >
                        <span>{edge.total_flows}</span>
                        {edge.dropped > 0 ? <span>· {edge.dropped}✕</span> : null}
                      </button>
                    )
                  })}

                  {Array.from(positions.values()).map(({ node, x, y }) => {
                    const isSelected = selectedNodeId === node.id
                    const isHighlighted = !highlightedNodeIds || highlightedNodeIds.has(node.id)
                    const portsPreview = node.ports.slice(0, 2).map((p) => `:${p}`).join(" ")
                    const extraPorts = node.ports.length > 2 ? ` +${node.ports.length - 2}` : ""
                    return (
                      <button
                        key={node.id}
                        type="button"
                        data-testid={`flow-node-${node.id}`}
                        aria-pressed={isSelected}
                        onClick={() => handleSelectNode(node)}
                        style={{ left: x, top: y, width: NODE_W, height: NODE_H }}
                        className={`absolute z-10 flex flex-col justify-between rounded-lg border bg-panel p-2.5 text-left shadow-panel transition-all focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent ${
                          isSelected
                            ? "border-accent ring-2 ring-accent/25"
                            : node.dropped > 0
                              ? "border-danger/45 hover:border-danger"
                              : node.anomalies > 0
                                ? "border-warning/45 hover:border-warning"
                                : "border-line hover:border-accent/60"
                        } ${isHighlighted ? "opacity-100" : "opacity-45 hover:opacity-90"}`}
                      >
                        <div className="flex items-center justify-between gap-1.5">
                          <span className="inline-flex min-w-0 items-center gap-1.5 text-[11px] text-muted">
                            <span
                              className={`h-2 w-2 shrink-0 rounded-full ${nodeHealthDotClass(node)}`}
                              aria-hidden="true"
                            />
                            <span className="truncate font-mono">{node.namespace || "external"}</span>
                          </span>
                          <span className="shrink-0 rounded bg-panel-inset px-1.5 py-0.5 font-mono text-[10px] font-medium tabular-nums text-muted">
                            {node.total_flows} {copy.flowUnitFlows}
                          </span>
                        </div>

                        <div
                          className="truncate font-mono text-xs font-semibold text-ink"
                          title={node.label}
                        >
                          {node.label}
                        </div>

                        <div className="flex items-center justify-between gap-1.5 text-[10px] font-mono tabular-nums">
                          <span className="truncate text-muted">
                            {portsPreview ? `${portsPreview}${extraPorts}` : "—"}
                          </span>
                          {node.dropped > 0 ? (
                            <span className="shrink-0 font-semibold text-danger-ink">
                              {node.dropped} {copy.flowDroppedLabel}
                            </span>
                          ) : node.error > 0 ? (
                            <span className="shrink-0 font-semibold text-warning-ink">
                              {node.error} {copy.flowErrLabel}
                            </span>
                          ) : null}
                        </div>
                      </button>
                    )
                  })}
                </div>
              </div>
            )}
          </CardContent>
        </Card>
      )}

      <Card data-testid="flow-inspector-panel" className="border-line bg-panel shadow-panel">
        <CardHeader className="flex flex-col gap-2.5 border-b border-line px-4 py-3 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex min-w-0 flex-wrap items-center gap-2 text-xs">
            {selectedNode ? (
              <>
                <span className="font-semibold text-muted">{copy.flowSelectedNode}:</span>
                <Badge tone="info" className="font-mono">
                  {selectedNode.namespace ? `${selectedNode.namespace}/${selectedNode.label}` : selectedNode.label}
                </Badge>
              </>
            ) : selectedEdge ? (
              <>
                <span className="font-semibold text-muted">{copy.flowSelectedEdge}:</span>
                <Badge tone={selectedEdge.health === "dropped" ? "danger" : "neutral"} className="font-mono">
                  {`${nodeLabelById.get(selectedEdge.source) ?? selectedEdge.source} -> ${nodeLabelById.get(selectedEdge.target) ?? selectedEdge.target}`}
                </Badge>
                {selectedEdge.top_drop_reason ? (
                  <Badge tone="danger" className="font-mono">
                    {selectedEdge.top_drop_reason}
                  </Badge>
                ) : null}
              </>
            ) : (
              <span className="font-semibold text-ink">{copy.flowSelectedAll}</span>
            )}
          </div>

          <div
            className="flex flex-wrap items-center gap-1"
            role="tablist"
            aria-label={copy.flowMapHeading}
          >
            {(
              [
                {
                  id: "flows" as const,
                  label: copy.flowInspectorFlowsTab,
                  icon: Activity,
                  count: filteredFlows.length,
                },
                {
                  id: "logs" as const,
                  label: copy.flowInspectorLogsTab,
                  icon: FileText,
                  count: logJumpTargets.length,
                },
                {
                  id: "traces" as const,
                  label: copy.flowInspectorTracesTab,
                  icon: AlertTriangle,
                  count: undefined,
                },
              ] as const
            ).map(({ id, label, icon: Icon, count }) => {
              const active = inspectorTab === id
              return (
                <button
                  key={id}
                  type="button"
                  role="tab"
                  aria-selected={active}
                  data-testid={`flow-inspector-tab-${id}`}
                  onClick={() => handleSwitchInspectorTab(id)}
                  className={`inline-flex h-7 items-center gap-1.5 rounded-md border px-2.5 text-xs font-medium transition-colors ${
                    active
                      ? "border-accent bg-accent-soft text-accent"
                      : "border-line bg-panel-inset text-muted hover:text-ink"
                  }`}
                >
                  <Icon className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{label}</span>
                  {count !== undefined ? (
                    <span className="font-mono text-[11px] tabular-nums opacity-80">{count}</span>
                  ) : null}
                </button>
              )
            })}
          </div>
        </CardHeader>

        <CardContent className="p-4">
          {inspectorTab === "flows" ? (
            filteredFlows.length === 0 ? (
              <div className="py-6 text-center text-xs text-muted">{copy.flowEmptyRecords}</div>
            ) : (
              <div
                data-testid="flow-records-table"
                className="max-h-[360px] overflow-auto rounded-md border border-line"
              >
                <table className="w-full border-collapse text-left text-xs">
                  <thead className="sticky top-0 bg-panel-inset text-[11px] font-medium text-muted">
                    <tr className="border-b border-line">
                      <th className="px-3 py-2 whitespace-nowrap">{copy.flowColTime}</th>
                      <th className="px-3 py-2">{copy.flowColRoute}</th>
                      <th className="px-3 py-2 whitespace-nowrap">{copy.flowColProto}</th>
                      <th className="px-3 py-2">{copy.flowColVerdict}</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-line">
                    {filteredFlows.map((flow) => {
                      const srcText = flow.source_pod || flow.source_label
                      const dstText = flow.dest_pod || flow.dest_label
                      const portSuffix = flow.dest_port !== null ? `:${flow.dest_port}` : ""
                      return (
                        <tr key={flow.id} className="hover:bg-panel-inset/60">
                          <td
                            className="px-3 py-1.5 font-mono text-[11px] tabular-nums text-muted whitespace-nowrap"
                            title={flow.timestamp}
                          >
                            {formatFlowTimestamp(flow.timestamp)}
                          </td>
                          <td className="px-3 py-1.5 font-mono text-xs text-ink">
                            <span className="inline-flex flex-wrap items-center gap-1">
                              <span>{srcText}</span>
                              <ArrowRight className="h-3 w-3 text-muted" aria-hidden="true" />
                              <span>{`${dstText}${portSuffix}`}</span>
                            </span>
                          </td>
                          <td className="px-3 py-1.5 font-mono text-[11px] text-muted whitespace-nowrap">
                            <span>{flow.protocol}</span>
                            {flow.tcp_flags.length > 0 ? (
                              <span className="ml-1.5 text-ink">
                                [{flow.tcp_flags.join(",")}]
                              </span>
                            ) : null}
                          </td>
                          <td className="px-3 py-1.5 text-xs">
                            <div className="flex flex-wrap items-center gap-1.5">
                              <span
                                className={`inline-flex rounded border px-1.5 py-0.5 font-mono text-[10px] font-medium ${verdictBadgeClass(flow.verdict, flow.is_anomaly)}`}
                              >
                                {flow.verdict}
                              </span>
                              {flow.drop_reason ? (
                                <span className="font-mono text-[11px] text-danger-ink">
                                  {flow.drop_reason}
                                </span>
                              ) : null}
                              {flow.l7_summary ? (
                                <span className="truncate max-w-[20rem] font-mono text-[11px] text-muted" title={flow.l7_summary}>
                                  {flow.l7_summary}
                                </span>
                              ) : null}
                            </div>
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            )
          ) : null}

          {inspectorTab === "logs" ? (
            <div data-testid="flow-inspector-logs" className="space-y-3">
              <div className="text-xs font-semibold text-ink">{copy.flowLogsMatchHeading}</div>
              {logJumpTargets.length === 0 ? (
                <p className="text-xs text-muted">{copy.flowLogsEmptyDesc}</p>
              ) : (
                <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
                  {logJumpTargets.map((target) => (
                    <div
                      key={target.key}
                      className="flex items-center justify-between gap-2 rounded-md border border-line bg-panel-inset px-3 py-2"
                    >
                      <div className="min-w-0">
                        <div className="truncate font-mono text-xs font-medium text-ink" title={target.label}>
                          {target.pod || target.app || target.label}
                        </div>
                        <div className="truncate text-[11px] text-muted">
                          {target.namespace || "cluster"}
                        </div>
                      </div>
                      <Button
                        type="button"
                        variant="secondary"
                        size="small"
                        onClick={() =>
                          onJumpToLogs({
                            namespace: target.namespace || undefined,
                            app: target.app,
                            pod: target.pod,
                          })
                        }
                      >
                        {copy.flowOpenPodLogs}
                      </Button>
                    </div>
                  ))}
                </div>
              )}
            </div>
          ) : null}

          {inspectorTab === "traces" ? (
            !tempoConfigured || (tracesData && !tracesData.configured) ? (
              <StatePanel
                kind="empty"
                title={copy.tempoUnconfiguredTitle}
                description={copy.tempoUnconfiguredDesc}
              />
            ) : (
              <TracesPanel
                copy={copy}
                services={traceServices}
                serviceFilter={traceServiceFilter}
                statusFilter={traceStatusFilter}
                minDurationMs={traceMinDurationMs}
                rangeFilter={traceRangeFilter}
                directTraceId={directTraceId}
                traces={tracesData}
                loading={tracesLoading}
                error={tracesError}
                onServiceChange={onTraceServiceChange}
                onStatusChange={onTraceStatusChange}
                onMinDurationChange={onTraceMinDurationChange}
                onRangeChange={onTraceRangeChange}
                onDirectTraceIdChange={onDirectTraceIdChange}
                onSearch={() => onSearchTraces()}
                onInspectTrace={onInspectTrace}
              />
            )
          ) : null}
        </CardContent>
      </Card>
    </div>
  )
}
