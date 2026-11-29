import {
  Badge,
  Button,
  Card,
  CardContent,
  CardHeader,
  DataTable,
  type DataTableColumn,
} from "@reliaforge/plugin-sdk"
import { Play } from "lucide-react"
import { useEffect, useMemo, useRef, useState, type MouseEvent } from "react"
import type { ObservabilityCopy } from "./i18n"
import type {
  MetricSeriesPoint,
  PromqlExploreMode,
  PromqlExploreRange,
  PromqlExploreResponse,
  PromqlExploreSeries,
} from "./types"

export interface PromqlExplorerPanelProps {
  copy: ObservabilityCopy
  query: string
  mode: PromqlExploreMode
  range: PromqlExploreRange
  result: PromqlExploreResponse | null
  loading: boolean
  error: string | null
  onQueryChange: (q: string) => void
  onModeChange: (m: PromqlExploreMode) => void
  onRangeChange: (r: PromqlExploreRange) => void
  onExecute: (
    overrideQuery?: string,
    overrideMode?: PromqlExploreMode,
    overrideRange?: PromqlExploreRange,
  ) => void
}

interface PromqlPresetSpec {
  id: string
  label: string
  unit: string
  expr: string
}

const EXPLORE_RANGES: readonly PromqlExploreRange[] = ["15m", "1h", "6h", "24h"]

const SERIES_PALETTE = [
  "#2563eb",
  "#16a34a",
  "#d97706",
  "#dc2626",
  "#7c3aed",
  "#0891b2",
  "#db2777",
  "#65a30d",
] as const

const DEFAULT_SVG_WIDTH = 960
const SVG_HEIGHT = 220
const PAD_LEFT = 68
const PAD_RIGHT = 18
const PAD_TOP = 14
const PAD_BOTTOM = 26
const PLOT_HEIGHT = SVG_HEIGHT - PAD_TOP - PAD_BOTTOM

const AGGREGATE_KEYWORDS = new Set([
  "sum",
  "avg",
  "min",
  "max",
  "count",
  "rate",
  "irate",
  "increase",
  "topk",
  "bottomk",
  "histogram_quantile",
  "by",
  "without",
  "vector",
  "or",
  "and",
  "unless",
])

interface IndexedSeriesRow {
  rowKey: string
  index: number
  color: string
  displayName: string
  series: PromqlExploreSeries
}

function getSeriesColor(index: number): string {
  return SERIES_PALETTE[index % SERIES_PALETTE.length]
}

function formatNumericValue(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—"
  const abs = Math.abs(value)
  if (abs >= 1_000_000_000) return `${(value / 1_000_000_000).toFixed(2)}G`
  if (abs >= 1_000_000) return `${(value / 1_000_000).toFixed(2)}M`
  if (abs >= 10_000) return `${(value / 1_000).toFixed(1)}k`
  if (Number.isInteger(value)) return String(value)
  if (abs >= 100) return value.toFixed(1)
  if (abs >= 1) return value.toFixed(2)
  return value.toFixed(3)
}

function formatMetricValue(value: number | null | undefined, unit = ""): string {
  const base = formatNumericValue(value)
  if (base === "—" || !unit) return base
  if (unit === "%" || unit === "/s") return `${base}${unit}`
  return `${base} ${unit}`
}

function formatAxisTime(rawTime: number): string {
  if (!Number.isFinite(rawTime)) return ""
  const ms = rawTime > 1e11 ? rawTime : rawTime * 1000
  const date = new Date(ms)
  const hh = String(date.getHours()).padStart(2, "0")
  const mm = String(date.getMinutes()).padStart(2, "0")
  return `${hh}:${mm}`
}

function inferPromqlUnit(expr: string, presetUnit?: string): string {
  if (presetUnit !== undefined) return presetUnit
  const lower = expr.toLowerCase()
  if (lower.includes("/ 1048576") || lower.includes("/1048576") || lower.includes("mib")) return "MiB"
  if (lower.includes("100 *") || lower.includes("100*")) return "%"
  if (lower.includes("1000 *") || lower.includes("1000*") || lower.includes("latency")) return "ms"
  if (lower.includes("rate(") || lower.includes("irate(")) return "/s"
  return ""
}

function summarizePromqlExpr(expr: string, fallback: string): string {
  const trimmed = expr.trim()
  if (!trimmed) return fallback
  const matches = trimmed.matchAll(/\b([a-zA-Z_:][a-zA-Z0-9_:]*)\b/g)
  for (const match of matches) {
    const token = match[1]
    if (!AGGREGATE_KEYWORDS.has(token.toLowerCase())) {
      return token
    }
  }
  return trimmed.length > 42 ? `${trimmed.slice(0, 39)}...` : trimmed
}

function resolveSeriesDisplayName(
  rawName: string,
  queryExpr: string,
  presetLabel: string | undefined,
  fallback: string,
): string {
  const trimmed = rawName.trim()
  if (trimmed && trimmed.toLowerCase() !== "series") return trimmed
  return presetLabel || summarizePromqlExpr(queryExpr, fallback)
}

function findPointAtTime(
  points: readonly MetricSeriesPoint[],
  targetTime: number,
): MetricSeriesPoint | null {
  let exact: MetricSeriesPoint | null = null
  for (const pt of points) {
    if (pt.time === targetTime && Number.isFinite(pt.value)) {
      exact = pt
      break
    }
  }
  if (exact) return exact

  let nearest: MetricSeriesPoint | null = null
  let bestDelta = Infinity
  for (const pt of points) {
    if (!Number.isFinite(pt.value)) continue
    const delta = Math.abs(pt.time - targetTime)
    if (delta < bestDelta) {
      bestDelta = delta
      nearest = pt
    }
  }
  return nearest
}

function PromqlRangeChart({
  copy,
  unit,
  rows,
}: {
  copy: ObservabilityCopy
  unit: string
  rows: readonly IndexedSeriesRow[]
}) {
  const containerRef = useRef<HTMLDivElement>(null)
  const [svgWidth, setSvgWidth] = useState(DEFAULT_SVG_WIDTH)
  const [hiddenIndices, setHiddenIndices] = useState<number[]>([])
  const [highlightedIdx, setHighlightedIdx] = useState<number | null>(null)
  const [hoverIdx, setHoverIdx] = useState<number | null>(null)

  useEffect(() => {
    const el = containerRef.current
    if (!el || typeof ResizeObserver === "undefined") return
    const updateWidth = () => {
      const measured = Math.floor(el.clientWidth)
      if (measured > 160) setSvgWidth(measured)
    }
    updateWidth()
    const observer = new ResizeObserver((entries) => {
      const entry = entries[0]
      const measured = Math.floor(entry?.contentRect.width ?? el.clientWidth)
      if (measured > 160) setSvgWidth(measured)
    })
    observer.observe(el)
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    setHiddenIndices([])
    setHighlightedIdx(null)
    setHoverIdx(null)
  }, [rows])

  const plotWidth = Math.max(120, svgWidth - PAD_LEFT - PAD_RIGHT)

  const indexedSeries = useMemo(
    () =>
      rows.map((row) => ({
        ...row,
        finitePoints: row.series.points.filter(
          (pt) => Number.isFinite(pt.time) && Number.isFinite(pt.value),
        ),
      })),
    [rows],
  )

  const hiddenSet = useMemo(() => new Set(hiddenIndices), [hiddenIndices])

  const visibleWithPoints = useMemo(() => {
    const active = indexedSeries.filter(
      (entry) => !hiddenSet.has(entry.index) && entry.finitePoints.length > 0,
    )
    if (active.length > 0) return active
    return indexedSeries.filter((entry) => entry.finitePoints.length > 0)
  }, [hiddenSet, indexedSeries])

  const chartBounds = useMemo(() => {
    const timestamps = Array.from(
      new Set(visibleWithPoints.flatMap((entry) => entry.finitePoints.map((pt) => pt.time))),
    ).sort((a, b) => a - b)

    const values = visibleWithPoints.flatMap((entry) => entry.finitePoints.map((pt) => pt.value))
    if (timestamps.length === 0 || values.length === 0) {
      return null
    }

    const minTime = timestamps[0]
    const maxTime = timestamps[timestamps.length - 1]
    const rawMin = Math.min(...values)
    const rawMax = Math.max(...values)

    let minVal = rawMin
    let maxVal = rawMax
    if (minVal === maxVal) {
      const pad = Math.max(1, Math.abs(minVal) * 0.1)
      minVal -= pad
      maxVal += pad
    }

    const midVal = (minVal + maxVal) / 2
    return {
      timestamps,
      minTime,
      maxTime,
      minVal,
      midVal,
      maxVal,
    }
  }, [visibleWithPoints])

  const toggleSeries = (idx: number) => {
    setHiddenIndices((prev) =>
      prev.includes(idx) ? prev.filter((item) => item !== idx) : [...prev, idx],
    )
  }

  const projectX = (time: number): number => {
    if (!chartBounds || chartBounds.maxTime === chartBounds.minTime) {
      return PAD_LEFT + plotWidth / 2
    }
    return (
      PAD_LEFT
      + ((time - chartBounds.minTime) / (chartBounds.maxTime - chartBounds.minTime)) * plotWidth
    )
  }

  const projectY = (value: number): number => {
    if (!chartBounds || chartBounds.maxVal === chartBounds.minVal) {
      return PAD_TOP + PLOT_HEIGHT / 2
    }
    const ratio = (value - chartBounds.minVal) / (chartBounds.maxVal - chartBounds.minVal)
    return PAD_TOP + PLOT_HEIGHT - ratio * PLOT_HEIGHT
  }

  const handleMouseMove = (event: MouseEvent<SVGRectElement>) => {
    if (!chartBounds || chartBounds.timestamps.length === 0) return
    const rect = event.currentTarget.getBoundingClientRect()
    if (rect.width <= 0) return
    const ratio = Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width))
    const targetTime =
      chartBounds.minTime + ratio * (chartBounds.maxTime - chartBounds.minTime)

    let bestIdx = 0
    let bestDelta = Infinity
    chartBounds.timestamps.forEach((ts, idx) => {
      const delta = Math.abs(ts - targetTime)
      if (delta < bestDelta) {
        bestDelta = delta
        bestIdx = idx
      }
    })
    setHoverIdx(bestIdx)
  }

  const hoveredTime =
    chartBounds && hoverIdx !== null ? (chartBounds.timestamps[hoverIdx] ?? null) : null
  const hoveredX = hoveredTime !== null ? projectX(hoveredTime) : null

  const xTicks = useMemo(() => {
    if (!chartBounds || chartBounds.timestamps.length === 0) return []
    const ts = chartBounds.timestamps
    if (ts.length === 1) {
      return [{ time: ts[0], x: PAD_LEFT + plotWidth / 2, anchor: "middle" as const }]
    }
    const midIdx = Math.floor((ts.length - 1) / 2)
    const span = chartBounds.maxTime - chartBounds.minTime
    const ticks: Array<{ time: number; x: number; anchor: "start" | "middle" | "end" }> = [
      { time: ts[0], x: PAD_LEFT, anchor: "start" },
    ]
    if (ts.length > 2) {
      const midX =
        span === 0
          ? PAD_LEFT + plotWidth / 2
          : PAD_LEFT + ((ts[midIdx] - chartBounds.minTime) / span) * plotWidth
      ticks.push({ time: ts[midIdx], x: midX, anchor: "middle" })
    }
    ticks.push({
      time: ts[ts.length - 1],
      x: PAD_LEFT + plotWidth,
      anchor: "end",
    })
    return ticks
  }, [chartBounds, plotWidth])

  if (!chartBounds) return null

  return (
    <div
      ref={containerRef}
      data-testid="promql-range-chart"
      className="space-y-2 rounded-md border border-line bg-panel-inset p-3"
    >
      <div
        data-testid="promql-chart-hover-readout"
        className="flex min-h-8 h-8 items-center gap-3 overflow-x-auto whitespace-nowrap border-b border-line pb-1.5 text-[11px]"
      >
        {hoveredTime !== null ? (
          <>
            <span className="shrink-0 font-mono font-semibold tabular-nums text-ink">
              {formatAxisTime(hoveredTime)}
            </span>
            {indexedSeries.map((entry) => {
              if (hiddenSet.has(entry.index) || entry.finitePoints.length === 0) return null
              const pt = findPointAtTime(entry.finitePoints, hoveredTime)
              if (!pt) return null
              return (
                <span
                  key={`readout-${entry.index}`}
                  className="inline-flex shrink-0 items-center gap-1.5 font-mono text-muted"
                >
                  <span
                    className="h-1.5 w-1.5 shrink-0 rounded-full"
                    style={{ backgroundColor: entry.color }}
                    aria-hidden="true"
                  />
                  <span className="max-w-[12rem] truncate text-ink">{entry.displayName}</span>
                  <span className="tabular-nums font-medium text-ink">
                    {formatMetricValue(pt.value, unit)}
                  </span>
                </span>
              )
            })}
          </>
        ) : (
          <span className="text-muted">{copy.promqlHoverHint}</span>
        )}
      </div>

      <div className="flex flex-wrap items-center gap-1.5">
        {indexedSeries.map((entry) => {
          const isHidden = hiddenSet.has(entry.index)
          const isHighlighted = highlightedIdx === entry.index
          return (
            <button
              key={`${entry.index}-${entry.displayName}`}
              type="button"
              aria-pressed={!isHidden}
              onClick={() => toggleSeries(entry.index)}
              onMouseEnter={() => setHighlightedIdx(entry.index)}
              onMouseLeave={() => setHighlightedIdx(null)}
              className={`inline-flex max-w-full items-center gap-1.5 rounded border px-2 py-0.5 font-mono text-[11px] transition-opacity ${
                isHidden
                  ? "border-line bg-panel text-muted line-through opacity-50"
                  : isHighlighted
                    ? "border-accent bg-panel text-ink"
                    : "border-line bg-panel text-ink hover:border-accent/60"
              }`}
              title={entry.displayName}
            >
              <span
                className="h-2 w-2 shrink-0 rounded-full"
                style={{ backgroundColor: entry.color }}
                aria-hidden="true"
              />
              <span className="truncate">{entry.displayName}</span>
            </button>
          )
        })}
      </div>

      <svg
        viewBox={`0 0 ${svgWidth} ${SVG_HEIGHT}`}
        style={{ height: `${SVG_HEIGHT}px` }}
        className="w-full select-none overflow-visible"
        role="img"
        aria-label={copy.promqlHeading}
      >
        {[
          { y: PAD_TOP, label: formatMetricValue(chartBounds.maxVal, unit) },
          { y: PAD_TOP + PLOT_HEIGHT / 2, label: formatMetricValue(chartBounds.midVal, unit) },
          { y: PAD_TOP + PLOT_HEIGHT, label: formatMetricValue(chartBounds.minVal, unit) },
        ].map((tick) => (
          <g key={tick.y}>
            <line
              x1={PAD_LEFT}
              x2={PAD_LEFT + plotWidth}
              y1={tick.y}
              y2={tick.y}
              stroke="currentColor"
              strokeWidth={1}
              strokeDasharray="2 3"
              className="text-line"
            />
            <text
              x={PAD_LEFT - 8}
              y={tick.y + 3}
              textAnchor="end"
              className="fill-muted font-mono text-[10px] tabular-nums"
            >
              {tick.label}
            </text>
          </g>
        ))}

        {xTicks.map((tick, idx) => (
          <text
            key={`${tick.time}-${idx}`}
            x={tick.x}
            y={SVG_HEIGHT - 6}
            textAnchor={tick.anchor}
            className="fill-muted font-mono text-[10px] tabular-nums"
          >
            {formatAxisTime(tick.time)}
          </text>
        ))}

        {indexedSeries.map((entry) => {
          if (hiddenSet.has(entry.index) || entry.finitePoints.length === 0) return null
          const dimmed = highlightedIdx !== null && highlightedIdx !== entry.index
          const opacity = dimmed ? 0.25 : 0.95
          const strokeWidth = highlightedIdx === entry.index ? 2.5 : 1.75

          if (entry.finitePoints.length === 1) {
            const pt = entry.finitePoints[0]
            return (
              <circle
                key={entry.index}
                cx={projectX(pt.time)}
                cy={projectY(pt.value)}
                r={3.5}
                fill={entry.color}
                fillOpacity={opacity}
              />
            )
          }

          const pathData = entry.finitePoints
            .map((pt, pointIdx) => {
              const cmd = pointIdx === 0 ? "M" : "L"
              return `${cmd}${projectX(pt.time).toFixed(1)},${projectY(pt.value).toFixed(1)}`
            })
            .join(" ")

          return (
            <path
              key={entry.index}
              d={pathData}
              fill="none"
              stroke={entry.color}
              strokeWidth={strokeWidth}
              strokeOpacity={opacity}
              strokeLinecap="round"
              strokeLinejoin="round"
            />
          )
        })}

        {hoveredTime !== null && hoveredX !== null ? (
          <g>
            <line
              x1={hoveredX}
              x2={hoveredX}
              y1={PAD_TOP}
              y2={PAD_TOP + PLOT_HEIGHT}
              stroke="currentColor"
              strokeWidth={1}
              strokeDasharray="3 3"
              className="text-muted"
            />
            {indexedSeries.map((entry) => {
              if (hiddenSet.has(entry.index) || entry.finitePoints.length === 0) return null
              const pt = findPointAtTime(entry.finitePoints, hoveredTime)
              if (!pt) return null
              return (
                <circle
                  key={`hover-${entry.index}`}
                  cx={projectX(pt.time)}
                  cy={projectY(pt.value)}
                  r={3.5}
                  fill={entry.color}
                  strokeWidth={1.5}
                  className="stroke-panel"
                />
              )
            })}
          </g>
        ) : null}

        <rect
          x={PAD_LEFT}
          y={PAD_TOP}
          width={plotWidth}
          height={PLOT_HEIGHT}
          fill="transparent"
          className="cursor-crosshair"
          data-testid="promql-chart-overlay"
          onMouseMove={handleMouseMove}
          onMouseLeave={() => setHoverIdx(null)}
        />
      </svg>
    </div>
  )
}

export function PromqlExplorerPanel({
  copy,
  query,
  mode,
  range,
  result,
  loading,
  error,
  onQueryChange,
  onModeChange,
  onRangeChange,
  onExecute,
}: PromqlExplorerPanelProps) {
  const presets = useMemo<readonly PromqlPresetSpec[]>(
    () => [
      {
        id: "cpu",
        label: copy.promqlPresetCpu,
        unit: "%",
        expr: '100 * (1 - avg(rate(node_cpu_seconds_total{mode="idle"}[5m])))',
      },
      {
        id: "cpu_throttling",
        label: copy.promqlPresetCpuThrottling,
        unit: "%",
        expr: "100 * (sum(rate(container_cpu_cfs_throttled_periods_total[5m])) / (sum(rate(container_cpu_cfs_periods_total[5m])) > 0) or vector(0))",
      },
      {
        id: "mem",
        label: copy.promqlPresetMem,
        unit: "MiB",
        expr: 'topk(5, sum by (namespace) (container_memory_working_set_bytes{container!=""})) / 1048576',
      },
      {
        id: "disk_io",
        label: copy.promqlPresetDiskIo,
        unit: "ms",
        expr: "1000 * (sum(rate(node_disk_read_time_seconds_total[5m]) + rate(node_disk_write_time_seconds_total[5m])) / (sum(rate(node_disk_reads_completed_total[5m]) + rate(node_disk_writes_completed_total[5m])) > 0) or vector(0))",
      },
      {
        id: "network_errors",
        label: copy.promqlPresetNetErrors,
        unit: "/s",
        expr: "sum(rate(node_network_receive_errs_total[5m]) + rate(node_network_transmit_errs_total[5m]) + rate(node_network_receive_drop_total[5m]) + rate(node_network_transmit_drop_total[5m]))",
      },
      {
        id: "restarts",
        label: copy.promqlPresetRestarts,
        unit: "",
        expr: "topk(5, sum by (namespace, pod) (increase(kube_pod_container_status_restarts_total[24h])))",
      },
      {
        id: "http",
        label: copy.promqlPresetHttp,
        unit: "/s",
        expr: "sum(rate(http_requests_total[5m])) or sum(rate(traefik_service_requests_total[5m])) or sum(rate(nginx_ingress_controller_requests[5m])) or sum(rate(envoy_http_downstream_rq_total[5m]))",
      },
    ],
    [
      copy.promqlPresetCpu,
      copy.promqlPresetCpuThrottling,
      copy.promqlPresetDiskIo,
      copy.promqlPresetHttp,
      copy.promqlPresetMem,
      copy.promqlPresetNetErrors,
      copy.promqlPresetRestarts,
    ],
  )

  const activeQueryExpr = result?.query ?? query
  const matchedPreset = useMemo(
    () => presets.find((p) => p.expr === activeQueryExpr.trim() || p.expr === query.trim()),
    [activeQueryExpr, presets, query],
  )
  const inferredUnit = useMemo(
    () => inferPromqlUnit(activeQueryExpr, matchedPreset?.unit),
    [activeQueryExpr, matchedPreset?.unit],
  )

  const indexedRows: IndexedSeriesRow[] = useMemo(
    () =>
      (result?.series ?? []).map((series, index) => {
        const displayName = resolveSeriesDisplayName(
          series.name,
          activeQueryExpr,
          matchedPreset?.label,
          copy.promqlFallbackSeries,
        )
        return {
          rowKey: `${index}-${displayName}`,
          index,
          color: getSeriesColor(index),
          displayName,
          series,
        }
      }),
    [activeQueryExpr, copy.promqlFallbackSeries, matchedPreset?.label, result],
  )

  const hasRangePoints = Boolean(
    result && result.mode === "range" && result.series.some((s) => s.points.length > 0),
  )

  const summaryColumns: DataTableColumn<IndexedSeriesRow>[] = useMemo(
    () => [
      {
        id: "series",
        header: copy.promqlSeriesCol,
        accessor: (row) => row.displayName,
        sortValue: (row) => row.displayName,
        truncate: true,
        cell: (row) => (
          <div className="flex min-w-0 items-center gap-2">
            <span
              className="h-2 w-2 shrink-0 rounded-full"
              style={{ backgroundColor: row.color }}
              aria-hidden="true"
            />
            <span
              className="block max-w-[11rem] truncate font-mono text-xs text-ink sm:max-w-none"
              title={row.displayName}
            >
              {row.displayName}
            </span>
          </div>
        ),
      },
      {
        id: "min",
        header: copy.promqlMinCol,
        numeric: true,
        accessor: (row) => row.series.min_value,
        sortValue: (row) => row.series.min_value ?? Number.NEGATIVE_INFINITY,
        cell: (row) => (
          <span className="font-mono text-xs tabular-nums text-muted">
            {formatMetricValue(row.series.min_value, inferredUnit)}
          </span>
        ),
      },
      {
        id: "max",
        header: copy.promqlMaxCol,
        numeric: true,
        accessor: (row) => row.series.max_value,
        sortValue: (row) => row.series.max_value ?? Number.NEGATIVE_INFINITY,
        cell: (row) => (
          <span className="font-mono text-xs tabular-nums text-muted">
            {formatMetricValue(row.series.max_value, inferredUnit)}
          </span>
        ),
      },
      {
        id: "last",
        header: copy.promqlLastCol,
        numeric: true,
        accessor: (row) => row.series.last_value,
        sortValue: (row) => row.series.last_value ?? Number.NEGATIVE_INFINITY,
        cell: (row) => (
          <span className="font-mono text-xs font-medium tabular-nums text-ink">
            {formatMetricValue(row.series.last_value, inferredUnit)}
          </span>
        ),
      },
    ],
    [copy.promqlLastCol, copy.promqlMaxCol, copy.promqlMinCol, copy.promqlSeriesCol, inferredUnit],
  )

  const instantColumns: DataTableColumn<IndexedSeriesRow>[] = useMemo(
    () => [
      {
        id: "series",
        header: copy.promqlSeriesCol,
        accessor: (row) => row.displayName,
        sortValue: (row) => row.displayName,
        truncate: true,
        cell: (row) => (
          <span
            className="block max-w-[14rem] truncate font-mono text-xs text-ink sm:max-w-none"
            title={row.displayName}
          >
            {row.displayName}
          </span>
        ),
      },
      {
        id: "value",
        header: copy.promqlValueCol,
        numeric: true,
        accessor: (row) => row.series.instant_value ?? row.series.last_value,
        sortValue: (row) =>
          row.series.instant_value ?? row.series.last_value ?? Number.NEGATIVE_INFINITY,
        cell: (row) => (
          <span className="font-mono text-xs font-medium tabular-nums text-ink">
            {formatMetricValue(row.series.instant_value ?? row.series.last_value, inferredUnit)}
          </span>
        ),
      },
    ],
    [copy.promqlSeriesCol, copy.promqlValueCol, inferredUnit],
  )

  return (
    <Card
      data-testid="promql-explorer-panel"
      className="min-w-0 border-line bg-panel shadow-panel"
    >
      <CardHeader className="flex flex-col gap-3 border-b border-line px-4 py-3 sm:flex-row sm:items-center sm:justify-between">
        <div className="min-w-0">
          <h2 className="text-sm font-semibold text-ink">{copy.promqlHeading}</h2>
          <p className="text-xs text-muted">{copy.promqlSubtitle}</p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div
            className="inline-flex items-center rounded-md border border-line bg-panel-inset p-0.5"
            role="group"
            aria-label={copy.promqlHeading}
          >
            {(["range", "instant"] as const).map((modeOpt) => {
              const active = mode === modeOpt
              const label =
                modeOpt === "range" ? copy.promqlModeRange : copy.promqlModeInstant
              return (
                <button
                  key={modeOpt}
                  type="button"
                  aria-pressed={active}
                  data-testid={`promql-mode-${modeOpt}`}
                  onClick={() => onModeChange(modeOpt)}
                  className={`h-6 rounded px-2.5 text-xs font-medium transition-colors ${
                    active ? "bg-accent-soft text-accent" : "text-muted hover:text-ink"
                  }`}
                >
                  {label}
                </button>
              )
            })}
          </div>

          <div className="inline-flex h-7 items-center gap-1.5 rounded-md border border-line bg-panel-inset px-2 text-xs">
            <span className="shrink-0 text-[11px] text-muted">{copy.labelRange}</span>
            <select
              aria-label={`${copy.promqlHeading} ${copy.labelRange}`}
              data-testid="promql-range-select"
              value={range}
              onChange={(e) => onRangeChange(e.target.value as PromqlExploreRange)}
              className="bg-transparent text-xs tabular-nums text-ink focus:outline-none"
            >
              {EXPLORE_RANGES.map((rangeOpt) => (
                <option key={rangeOpt} value={rangeOpt}>
                  {rangeOpt}
                </option>
              ))}
            </select>
          </div>
        </div>
      </CardHeader>

      <CardContent className="space-y-3.5 p-4">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="mr-0.5 text-[11px] font-medium text-muted">
            {copy.promqlPresetsLabel}
          </span>
          {presets.map((preset) => {
            const active = query.trim() === preset.expr
            return (
              <button
                key={preset.id}
                type="button"
                data-testid={`promql-preset-${preset.id}`}
                onClick={() => {
                  onQueryChange(preset.expr)
                  onExecute(preset.expr)
                }}
                className={`rounded-md border px-2 py-1 text-xs font-medium transition-colors ${
                  active
                    ? "border-accent bg-accent-soft text-accent"
                    : "border-line bg-panel-inset text-muted hover:text-ink"
                }`}
              >
                {preset.label}
              </button>
            )
          })}
        </div>

        <form
          className="flex flex-col gap-2 sm:flex-row sm:items-center"
          onSubmit={(e) => {
            e.preventDefault()
            onExecute()
          }}
        >
          <input
            type="text"
            data-testid="promql-query-input"
            aria-label={copy.promqlHeading}
            placeholder={copy.promqlPlaceholder}
            value={query}
            onChange={(e) => onQueryChange(e.target.value)}
            className="h-8 min-w-0 flex-1 rounded-md border border-line bg-panel-inset px-2.5 font-mono text-xs text-ink placeholder:text-muted focus:border-accent focus:outline-none"
          />
          <Button
            type="submit"
            variant="primary"
            size="small"
            data-testid="promql-execute-btn"
            disabled={loading}
            className="shrink-0"
          >
            <Play className="h-3.5 w-3.5" aria-hidden="true" />
            {loading ? copy.promqlRunning : copy.promqlRun}
          </Button>
        </form>

        {error ? (
          <div
            role="alert"
            className="rounded-md border border-danger/25 bg-danger-soft px-3 py-2 text-xs text-danger-ink"
          >
            {error}
          </div>
        ) : null}

        {loading && !result ? (
          <p className="text-xs text-muted">{copy.promqlRunning}</p>
        ) : null}

        {result ? (
          <div className="space-y-3">
            <div className="flex flex-wrap items-center gap-2">
              <Badge tone="neutral" data-testid="promql-duration-badge">
                {copy.promqlDurationMs.replace("{ms}", String(result.duration_ms))}
              </Badge>
              {result.truncated ? (
                <Badge tone="warning" data-testid="promql-truncated-badge">
                  {copy.promqlTruncated}
                </Badge>
              ) : null}
            </div>

            {hasRangePoints ? (
              <div className="space-y-3">
                <PromqlRangeChart copy={copy} unit={inferredUnit} rows={indexedRows} />
                <DataTable
                  columns={summaryColumns}
                  rows={indexedRows}
                  rowKey={(r) => r.rowKey}
                  density="compact"
                  emptyTitle={copy.promqlEmpty}
                  data-testid="promql-range-summary-table"
                />
              </div>
            ) : (
              <DataTable
                columns={instantColumns}
                rows={indexedRows}
                rowKey={(r) => r.rowKey}
                density="compact"
                emptyTitle={copy.promqlEmpty}
                data-testid="promql-instant-table"
              />
            )}
          </div>
        ) : null}
      </CardContent>
    </Card>
  )
}
