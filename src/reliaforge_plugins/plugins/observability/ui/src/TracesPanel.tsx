import {
  Badge,
  Button,
  DataTable,
  RelativeTime,
  StatePanel,
  Status,
  type DataTableColumn,
} from "@reliaforge/plugin-sdk"
import { useMemo, useState } from "react"
import type { ObservabilityCopy } from "./i18n"
import type {
  TraceSearchResponse,
  TraceStatusFilter,
  TraceSummaryItem,
  TraceTimeRange,
} from "./types"

export interface TracesPanelProps {
  copy: ObservabilityCopy
  services: string[]
  serviceFilter: string
  statusFilter: TraceStatusFilter
  minDurationMs: string
  rangeFilter: TraceTimeRange
  directTraceId: string
  traces: TraceSearchResponse | null
  loading: boolean
  error: string | null
  onServiceChange: (v: string) => void
  onStatusChange: (v: TraceStatusFilter) => void
  onMinDurationChange: (v: string) => void
  onRangeChange: (v: TraceTimeRange) => void
  onDirectTraceIdChange: (v: string) => void
  onSearch: () => void
  onInspectTrace: (traceId: string) => void
}

const TRACE_RANGES: readonly TraceTimeRange[] = ["15m", "1h", "6h", "24h"]
const HEX_TRACE_ID_RE = /^[0-9a-fA-F]{16,32}$/

export function TracesPanel({
  copy,
  services,
  serviceFilter,
  statusFilter,
  minDurationMs,
  rangeFilter,
  directTraceId,
  traces,
  loading,
  error,
  onServiceChange,
  onStatusChange,
  onMinDurationChange,
  onRangeChange,
  onDirectTraceIdChange,
  onSearch,
  onInspectTrace,
}: TracesPanelProps) {
  const [traceIdError, setTraceIdError] = useState<string | null>(null)

  const serviceOptions = useMemo(() => {
    if (serviceFilter && !services.includes(serviceFilter)) {
      return [serviceFilter, ...services]
    }
    return services
  }, [serviceFilter, services])

  const traceRows = useMemo(() => traces?.traces ?? [], [traces])

  const maxDurationMs = useMemo(
    () => Math.max(1, ...traceRows.map((row) => row.duration_ms)),
    [traceRows],
  )

  const columns = useMemo<DataTableColumn<TraceSummaryItem>[]>(
    () => [
      {
        id: "trace_id",
        header: copy.tracesColId,
        width: "8.5rem",
        nowrap: true,
        accessor: (row) => row.trace_id,
        cell: (row) => (
          <code className="font-mono text-xs text-accent" title={row.trace_id}>
            {row.trace_id.slice(0, 12)}
          </code>
        ),
      },
      {
        id: "root_service",
        header: copy.tracesColService,
        width: "9rem",
        nowrap: true,
        accessor: (row) => row.root_service,
        cell: (row) => (
          <Badge tone="neutral" className="font-mono">
            {row.root_service || "unknown"}
          </Badge>
        ),
      },
      {
        id: "root_operation",
        header: copy.tracesColOperation,
        minWidth: "11rem",
        truncate: true,
        accessor: (row) => row.root_operation,
        cell: (row) => (
          <span className="font-mono text-xs text-ink">{row.root_operation || "—"}</span>
        ),
      },
      {
        id: "span_count",
        header: copy.tracesColSpans,
        width: "5rem",
        numeric: true,
        nowrap: true,
        hideBelow: "sm",
        accessor: (row) => row.span_count,
        cell: (row) => <span className="tabular-nums text-xs text-ink">{row.span_count}</span>,
      },
      {
        id: "duration_ms",
        header: copy.tracesColDuration,
        width: "9.5rem",
        numeric: true,
        nowrap: true,
        accessor: (row) => row.duration_ms,
        cell: (row) => {
          const widthPct = Math.max(4, Math.min(100, (row.duration_ms / maxDurationMs) * 100))
          return (
            <div className="inline-flex items-center justify-end gap-2">
              <div className="hidden h-1.5 w-14 overflow-hidden rounded-full bg-neutral-soft sm:block">
                <div
                  className={`h-full rounded-full ${row.error_count > 0 ? "bg-danger" : "bg-accent"}`}
                  style={{ width: `${widthPct}%` }}
                />
              </div>
              <span className="w-16 text-right font-mono text-xs tabular-nums text-ink">
                {`${row.duration_ms.toFixed(1)} ms`}
              </span>
            </div>
          )
        },
      },
      {
        id: "status",
        header: copy.tracesColStatus,
        width: "7rem",
        nowrap: true,
        accessor: (row) => (row.error_count > 0 ? "error" : "ok"),
        cell: (row) => (
          <Status
            value={row.error_count > 0 ? "error" : "healthy"}
            label={
              row.error_count > 0
                ? `${copy.tracesStatusError} (${row.error_count})`
                : copy.tracesStatusOk
            }
          />
        ),
      },
      {
        id: "start_time",
        header: copy.tracesColStart,
        width: "7rem",
        nowrap: true,
        numeric: true,
        hideBelow: "md",
        accessor: (row) => row.start_time,
        cell: (row) => <RelativeTime value={row.start_time} className="text-xs text-muted" />,
      },
    ],
    [copy, maxDurationMs],
  )

  const handleDirectLookup = (e: React.FormEvent) => {
    e.preventDefault()
    const trimmed = directTraceId.trim()
    if (!HEX_TRACE_ID_RE.test(trimmed)) {
      setTraceIdError(copy.tracesTraceIdPlaceholder)
      return
    }
    setTraceIdError(null)
    onInspectTrace(trimmed)
  }

  return (
    <div data-testid="traces-panel" className="space-y-3">
      <div className="space-y-2 rounded-lg border border-line bg-panel p-2.5 shadow-panel">
        <form
          className="flex flex-wrap items-center gap-2"
          onSubmit={(e) => {
            e.preventDefault()
            onSearch()
          }}
        >
          <div className="inline-flex h-8 items-center gap-1.5 rounded-md border border-line bg-panel-inset px-2 text-xs">
            <span className="shrink-0 text-[11px] text-muted">{copy.tracesServiceLabel}</span>
            <select
              aria-label={copy.tracesServiceLabel}
              value={serviceFilter}
              onChange={(e) => onServiceChange(e.target.value)}
              className="max-w-[10rem] bg-transparent text-xs text-ink focus:outline-none"
            >
              <option value="">{copy.allValues}</option>
              {serviceOptions.map((svc) => (
                <option key={svc} value={svc}>
                  {svc}
                </option>
              ))}
            </select>
          </div>

          <div className="inline-flex h-8 items-center gap-1.5 rounded-md border border-line bg-panel-inset px-2 text-xs">
            <span className="shrink-0 text-[11px] text-muted">{copy.tracesStatusLabel}</span>
            <select
              aria-label={copy.tracesStatusLabel}
              value={statusFilter}
              onChange={(e) => onStatusChange(e.target.value as TraceStatusFilter)}
              className="bg-transparent text-xs text-ink focus:outline-none"
            >
              <option value="all">{copy.tracesStatusAll}</option>
              <option value="error">{copy.tracesStatusError}</option>
              <option value="ok">{copy.tracesStatusOk}</option>
            </select>
          </div>

          <div className="inline-flex h-8 items-center gap-1.5 rounded-md border border-line bg-panel-inset px-2 text-xs">
            <span className="shrink-0 text-[11px] text-muted">{copy.tracesMinDuration}</span>
            <input
              type="number"
              min={0}
              aria-label={copy.tracesMinDuration}
              value={minDurationMs}
              onChange={(e) => onMinDurationChange(e.target.value)}
              placeholder="0"
              className="w-20 bg-transparent text-xs tabular-nums text-ink placeholder:text-muted focus:outline-none"
            />
          </div>

          <div className="inline-flex h-8 items-center gap-1.5 rounded-md border border-line bg-panel-inset px-2 text-xs">
            <span className="shrink-0 text-[11px] text-muted">{copy.labelRange}</span>
            <select
              aria-label={copy.labelRange}
              value={rangeFilter}
              onChange={(e) => onRangeChange(e.target.value as TraceTimeRange)}
              className="bg-transparent text-xs tabular-nums text-ink focus:outline-none"
            >
              {TRACE_RANGES.map((r) => (
                <option key={r} value={r}>
                  {r}
                </option>
              ))}
            </select>
          </div>

          <Button type="submit" variant="primary" size="small" disabled={loading}>
            {copy.tracesSearchBtn}
          </Button>
        </form>

        <form className="flex flex-wrap items-center gap-2 border-t border-line pt-2" onSubmit={handleDirectLookup}>
          <input
            type="text"
            data-testid="trace-id-input"
            aria-label={copy.tracesColId}
            value={directTraceId}
            onChange={(e) => {
              setTraceIdError(null)
              onDirectTraceIdChange(e.target.value)
            }}
            placeholder={copy.tracesTraceIdPlaceholder}
            className="h-8 min-w-[12rem] flex-1 rounded-md border border-line bg-panel-inset px-2.5 font-mono text-xs text-ink placeholder:text-muted focus:border-accent focus:outline-none"
          />
          <Button
            type="submit"
            variant="secondary"
            size="small"
            data-testid="trace-id-inspect-btn"
          >
            {copy.tracesInspectBtn}
          </Button>
        </form>

        {traceIdError ? (
          <p role="alert" className="text-xs text-danger-ink">
            {traceIdError}
          </p>
        ) : null}
      </div>

      {error && !traces ? (
        <StatePanel
          kind="error"
          title={copy.errorTitle}
          description={error}
          onRetry={() => {
            onSearch()
            return Promise.resolve()
          }}
        />
      ) : (
        <>
          {error ? (
            <p
              role="alert"
              className="rounded-lg border border-danger/25 bg-danger-soft px-3.5 py-2 text-xs text-danger-ink"
            >
              {error}
            </p>
          ) : null}

          {!loading && traces && traceRows.length === 0 ? (
            <StatePanel
              kind="empty"
              title={copy.tracesEmptyTitle}
              description={copy.tracesEmptyDesc}
            />
          ) : (
            <DataTable
              columns={columns}
              rows={traceRows}
              rowKey={(row) => row.trace_id}
              density="compact"
              loading={loading}
              emptyTitle={copy.tracesEmptyTitle}
              emptyDescription={copy.tracesEmptyDesc}
              onRowClick={(row) => onInspectTrace(row.trace_id)}
              data-testid="traces-table"
            />
          )}
        </>
      )}
    </div>
  )
}
