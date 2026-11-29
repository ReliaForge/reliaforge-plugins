import { Badge, Button, Sheet, StatePanel, Status } from "@reliaforge/plugin-sdk"
import { useEffect, useMemo, useState } from "react"
import type { ObservabilityCopy } from "./i18n"
import type { TraceDetailResponse, TraceSpanItem } from "./types"

export interface TraceWaterfallSheetProps {
  open: boolean
  traceId: string | null
  trace: TraceDetailResponse | null
  loading: boolean
  error: string | null
  copy: ObservabilityCopy
  onClose: () => void
  onRetry: () => void
  onViewCorrelatedLogs: (params: { namespace?: string; pod?: string; traceId: string }) => void
}

const SERVICE_PALETTE = [
  "#2563eb",
  "#16a34a",
  "#d97706",
  "#dc2626",
  "#7c3aed",
  "#0891b2",
  "#db2777",
  "#65a30d",
] as const

const RULER_FRACTIONS = [0, 0.25, 0.5, 0.75, 1] as const

function hashServiceIndex(serviceName: string): number {
  let hash = 0
  for (let i = 0; i < serviceName.length; i += 1) {
    hash = (hash * 31 + serviceName.charCodeAt(i)) >>> 0
  }
  return hash % SERVICE_PALETTE.length
}

function formatTickMs(ms: number): string {
  if (ms >= 1000) return `${(ms / 1000).toFixed(2)}s`
  return `${ms.toFixed(ms > 0 && ms < 10 ? 1 : 0)}ms`
}

function spanStatusTone(status: TraceSpanItem["status"]): "danger" | "success" | "neutral" {
  if (status === "error") return "danger"
  if (status === "ok") return "success"
  return "neutral"
}

export function TraceWaterfallSheet({
  open,
  traceId,
  trace,
  loading,
  error,
  copy,
  onClose,
  onRetry,
  onViewCorrelatedLogs,
}: TraceWaterfallSheetProps) {
  const [selectedSpanId, setSelectedSpanId] = useState<string | null>(null)

  useEffect(() => {
    setSelectedSpanId(null)
  }, [trace?.trace_id, traceId])

  const serviceColorMap = useMemo(() => {
    const map = new Map<string, string>()
    const services = trace?.services ?? []
    services.forEach((svc, idx) => {
      map.set(svc, SERVICE_PALETTE[idx % SERVICE_PALETTE.length])
    })
    return map
  }, [trace?.services])

  const getServiceColor = (serviceName: string): string => {
    return serviceColorMap.get(serviceName) ?? SERVICE_PALETTE[hashServiceIndex(serviceName)]
  }

  const spans = useMemo(() => trace?.spans ?? [], [trace])

  const selectedSpan = useMemo<TraceSpanItem | null>(() => {
    if (spans.length === 0) return null
    if (selectedSpanId) {
      const matched = spans.find((span) => span.span_id === selectedSpanId)
      if (matched) return matched
    }
    return spans[0]
  }, [selectedSpanId, spans])

  const totalDurationMs = useMemo(() => {
    const maxSpanEnd = spans.reduce(
      (max, span) => Math.max(max, span.start_offset_ms + span.duration_ms),
      0,
    )
    return Math.max(trace?.duration_ms ?? 0, maxSpanEnd, 0.001)
  }, [spans, trace?.duration_ms])

  const effectiveTraceId = trace?.trace_id || traceId || ""
  const sheetTitle = effectiveTraceId
    ? `${copy.waterfallTitle} · ${effectiveTraceId.slice(0, 12)}`
    : copy.waterfallTitle

  const selectedAttrs = useMemo(
    () => Object.entries(selectedSpan?.attributes ?? {}),
    [selectedSpan],
  )

  return (
    <Sheet
      open={open}
      onClose={onClose}
      title={sheetTitle}
      size="xl"
      data-testid="trace-waterfall-sheet"
    >
      <div data-rf-plugin="observability" className="space-y-4">
        {loading ? (
          <StatePanel kind="loading" title={copy.waterfallLoading} />
        ) : error ? (
          <div
            role="alert"
            className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-danger/25 bg-danger-soft px-3 py-2 text-xs text-danger-ink"
          >
            <span>{error}</span>
            <Button type="button" variant="secondary" size="small" onClick={onRetry}>
              {copy.triageRetry}
            </Button>
          </div>
        ) : !trace || spans.length === 0 ? (
          <StatePanel kind="empty" title={copy.waterfallNotFound} />
        ) : (
          <>
            <div className="space-y-2.5 rounded-lg border border-line bg-panel-inset p-3.5">
              <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                <code className="font-mono text-ink break-all">{trace.trace_id}</code>
                <div className="flex flex-wrap items-center gap-3 tabular-nums">
                  <span>
                    <span className="text-muted">{copy.waterfallSelfTime}: </span>
                    <span className="font-mono font-semibold text-ink">
                      {`${trace.duration_ms.toFixed(1)} ms`}
                    </span>
                  </span>
                  <span>
                    <span className="text-muted">{copy.waterfallSpans}: </span>
                    <span className="font-semibold text-ink">{trace.span_count}</span>
                  </span>
                  <span>
                    <span className="text-muted">{copy.waterfallErrors}: </span>
                    <span
                      className={`font-semibold ${trace.error_count > 0 ? "text-danger-ink" : "text-ink"}`}
                    >
                      {trace.error_count}
                    </span>
                  </span>
                  <span>
                    <span className="text-muted">{copy.waterfallServices}: </span>
                    <span className="font-semibold text-ink">{trace.services.length}</span>
                  </span>
                </div>
              </div>

              {trace.services.length > 0 ? (
                <div className="flex flex-wrap items-center gap-1.5 border-t border-line pt-2">
                  {trace.services.map((svc) => (
                    <span
                      key={svc}
                      className="inline-flex items-center gap-1.5 rounded border border-line bg-panel px-2 py-0.5 font-mono text-[11px] text-ink"
                    >
                      <span
                        className="h-2 w-2 shrink-0 rounded-full"
                        style={{ backgroundColor: getServiceColor(svc) }}
                        aria-hidden="true"
                      />
                      <span>{svc}</span>
                    </span>
                  ))}
                </div>
              ) : null}
            </div>

            <div
              data-testid="trace-waterfall-grid"
              className="overflow-x-auto rounded-lg border border-line bg-panel"
            >
              <div className="min-w-[540px] divide-y divide-line">
                <div className="flex items-center gap-2 bg-panel-inset px-3 py-2 text-[11px] font-medium text-muted">
                  <div className="w-[13rem] sm:w-[18rem] shrink-0 truncate">
                    {copy.waterfallTimeline}
                  </div>
                  <div className="relative h-4 flex-1">
                    {RULER_FRACTIONS.map((fraction) => {
                      const label = formatTickMs(totalDurationMs * fraction)
                      const posClass =
                        fraction === 0
                          ? "left-0"
                          : fraction === 1
                            ? "right-0"
                            : "-translate-x-1/2"
                      return (
                        <span
                          key={fraction}
                          className={`absolute top-0 font-mono text-[10px] tabular-nums text-muted ${posClass}`}
                          style={
                            fraction > 0 && fraction < 1
                              ? { left: `${fraction * 100}%` }
                              : undefined
                          }
                        >
                          {label}
                        </span>
                      )
                    })}
                  </div>
                  <div className="w-16 shrink-0 text-right">{copy.waterfallSelfTime}</div>
                </div>

                {spans.map((span) => {
                  const isSelected = selectedSpan?.span_id === span.span_id
                  const serviceColor = getServiceColor(span.service_name)
                  const leftPct = Math.max(
                    0,
                    Math.min(98.5, (span.start_offset_ms / totalDurationMs) * 100),
                  )
                  const rawWidthPct = (span.duration_ms / totalDurationMs) * 100
                  const widthPct = Math.max(1.5, Math.min(100 - leftPct, rawWidthPct))

                  return (
                    <button
                      key={span.span_id}
                      type="button"
                      aria-pressed={isSelected}
                      onClick={() => setSelectedSpanId(span.span_id)}
                      className={`flex w-full items-center gap-2 px-3 py-1.5 text-left transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent ${
                        isSelected ? "bg-accent-soft/50" : "hover:bg-panel-inset/60"
                      }`}
                    >
                      <div
                        className="w-[13rem] sm:w-[18rem] shrink-0 flex items-center gap-1.5 min-w-0 pr-2"
                        style={{ paddingLeft: `${Math.min(span.depth, 6) * 12}px` }}
                      >
                        <span
                          className="h-2 w-2 shrink-0 rounded-full"
                          style={{ backgroundColor: serviceColor }}
                          aria-hidden="true"
                        />
                        <span
                          className="truncate font-mono text-xs text-ink"
                          title={`${span.service_name} · ${span.operation_name}`}
                        >
                          {span.service_name} · {span.operation_name}
                        </span>
                        {span.status === "error" ? (
                          <span
                            className="h-2 w-2 shrink-0 rounded-full bg-danger"
                            title={copy.tracesStatusError}
                            aria-label={copy.tracesStatusError}
                          />
                        ) : null}
                      </div>

                      <div className="relative flex-1 h-6 rounded bg-panel-inset/60 overflow-hidden">
                        <div
                          className={`absolute top-1.5 bottom-1.5 rounded-sm ${
                            span.status === "error" ? "bg-danger" : ""
                          }`}
                          style={{
                            left: `${leftPct}%`,
                            width: `${widthPct}%`,
                            ...(span.status !== "error" ? { backgroundColor: serviceColor } : {}),
                          }}
                        />
                      </div>

                      <span className="w-16 shrink-0 text-right tabular-nums font-mono text-[11px] text-ink">
                        {`${span.duration_ms.toFixed(1)} ms`}
                      </span>
                    </button>
                  )
                })}
              </div>
            </div>

            {selectedSpan ? (
              <section
                data-testid="trace-span-inspector"
                className="space-y-3 rounded-lg border border-line bg-panel-inset p-3.5"
              >
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div className="space-y-1.5 min-w-0">
                    <div className="font-mono text-xs font-semibold text-ink break-words">
                      {selectedSpan.service_name} · {selectedSpan.operation_name}
                    </div>
                    <div className="flex flex-wrap items-center gap-2 text-xs">
                      <Status
                        value={
                          selectedSpan.status === "error"
                            ? "error"
                            : selectedSpan.status === "ok"
                              ? "healthy"
                              : "unknown"
                        }
                        tone={spanStatusTone(selectedSpan.status)}
                        label={
                          selectedSpan.status === "error"
                            ? copy.tracesStatusError
                            : selectedSpan.status === "ok"
                              ? copy.tracesStatusOk
                              : copy.tracesStatusUnset
                        }
                      />
                      <code className="font-mono text-[11px] text-muted">
                        {selectedSpan.span_id}
                      </code>
                      <span className="tabular-nums text-[11px] text-muted">
                        {copy.waterfallOffset}: {selectedSpan.start_offset_ms.toFixed(1)} ms
                      </span>
                      <span className="tabular-nums text-[11px] text-muted">
                        {copy.waterfallSelfTime}: {selectedSpan.duration_ms.toFixed(1)} ms
                      </span>
                    </div>

                    {selectedSpan.status_message ? (
                      <p
                        className={`text-xs ${
                          selectedSpan.status === "error" ? "text-danger-ink" : "text-muted"
                        }`}
                      >
                        {selectedSpan.status_message}
                      </p>
                    ) : null}

                    {selectedSpan.k8s_namespace || selectedSpan.k8s_pod ? (
                      <div className="flex flex-wrap items-center gap-1.5">
                        {selectedSpan.k8s_namespace ? (
                          <Badge tone="info" className="font-mono">
                            {selectedSpan.k8s_namespace}
                          </Badge>
                        ) : null}
                        {selectedSpan.k8s_pod ? (
                          <Badge tone="neutral" className="font-mono">
                            {selectedSpan.k8s_pod}
                          </Badge>
                        ) : null}
                      </div>
                    ) : null}
                  </div>

                  <Button
                    type="button"
                    variant="secondary"
                    size="small"
                    data-testid="waterfall-correlated-logs-btn"
                    onClick={() =>
                      onViewCorrelatedLogs({
                        namespace: selectedSpan.k8s_namespace ?? undefined,
                        pod: selectedSpan.k8s_pod ?? undefined,
                        traceId: trace.trace_id,
                      })
                    }
                  >
                    {copy.waterfallCorrelatedLogs}
                  </Button>
                </div>

                <div className="space-y-1.5">
                  <h4 className="text-xs font-semibold text-ink">{copy.waterfallAttributes}</h4>
                  {selectedAttrs.length === 0 ? (
                    <p className="text-xs text-muted">{copy.waterfallNoAttrs}</p>
                  ) : (
                    <div className="overflow-hidden rounded-md border border-line bg-panel">
                      <table className="w-full text-left text-xs">
                        <tbody className="divide-y divide-line">
                          {selectedAttrs.map(([key, value]) => (
                            <tr key={key}>
                              <th
                                scope="row"
                                className="w-1/3 px-2.5 py-1.5 align-top font-mono text-[11px] font-medium text-muted break-all"
                              >
                                {key}
                              </th>
                              <td className="px-2.5 py-1.5 font-mono text-[11px] text-ink break-all">
                                {value}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </div>
              </section>
            ) : null}
          </>
        )}
      </div>
    </Sheet>
  )
}
