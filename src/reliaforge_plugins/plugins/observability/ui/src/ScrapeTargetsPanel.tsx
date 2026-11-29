import {
  Button,
  Card,
  CardContent,
  CardHeader,
  DataTable,
  Status,
  type DataTableColumn,
  type StatusTone,
} from "@reliaforge/plugin-sdk"
import { useMemo, useState } from "react"
import type { ObservabilityCopy } from "./i18n"
import type { ScrapeTargetItem, ScrapeTargetsResponse } from "./types"

export interface ScrapeTargetsPanelProps {
  copy: ObservabilityCopy
  data: ScrapeTargetsResponse | null
  loading: boolean
  error: string | null
  onRetry: () => void
}

type TargetStateFilter = "all" | "down" | "up"

interface TargetTableRow extends ScrapeTargetItem {
  rowKey: string
}

function targetStateTone(state: ScrapeTargetItem["state"]): StatusTone {
  if (state === "up") return "success"
  if (state === "down") return "danger"
  return "neutral"
}

export function ScrapeTargetsPanel({
  copy,
  data,
  loading,
  error,
  onRetry,
}: ScrapeTargetsPanelProps) {
  const [filter, setFilter] = useState<TargetStateFilter>("all")

  const targets = data?.targets ?? []
  const totalCount = data?.total ?? targets.length
  const upCount = data?.up ?? targets.filter((t) => t.state === "up").length
  const downCount = data?.down ?? targets.filter((t) => t.state === "down").length

  const summaryText = copy.targetsSummary
    .replace("{up}", String(upCount))
    .replace("{total}", String(totalCount))
    .replace("{down}", String(downCount))

  const rows: TargetTableRow[] = useMemo(() => {
    const filtered =
      filter === "all" ? targets : targets.filter((target) => target.state === filter)
    return filtered.map((target, idx) => ({
      ...target,
      rowKey: `${idx}-${target.job}-${target.instance}-${target.endpoint}`,
    }))
  }, [filter, targets])

  const filterPills = useMemo(
    () =>
      [
        { id: "all" as const, label: copy.targetsFilterAll, count: totalCount },
        { id: "down" as const, label: copy.targetsFilterDown, count: downCount },
        { id: "up" as const, label: copy.targetsFilterUp, count: upCount },
      ] as const,
    [
      copy.targetsFilterAll,
      copy.targetsFilterDown,
      copy.targetsFilterUp,
      downCount,
      totalCount,
      upCount,
    ],
  )

  const columns: DataTableColumn<TargetTableRow>[] = useMemo(
    () => [
      {
        id: "job",
        header: copy.targetsColJob,
        accessor: (row) => row.job,
        sortValue: (row) => row.job,
        truncate: true,
        cell: (row) => (
          <span
            className="block max-w-[9.5rem] truncate font-mono text-xs font-medium text-ink sm:max-w-none"
            title={row.job}
          >
            {row.job}
          </span>
        ),
      },
      {
        id: "instance",
        header: copy.targetsColInstance,
        accessor: (row) => row.instance,
        sortValue: (row) => row.instance,
        hideBelow: "sm",
        truncate: true,
        cell: (row) => (
          <span className="font-mono text-xs text-muted" title={row.instance}>
            {row.instance || "—"}
          </span>
        ),
      },
      {
        id: "endpoint",
        header: copy.targetsColEndpoint,
        accessor: (row) => row.endpoint,
        sortValue: (row) => row.endpoint,
        hideBelow: "lg",
        truncate: true,
        cell: (row) => (
          <span className="font-mono text-xs text-muted" title={row.endpoint}>
            {row.endpoint || "—"}
          </span>
        ),
      },
      {
        id: "state",
        header: copy.targetsColState,
        accessor: (row) => row.state,
        sortValue: (row) => row.state,
        nowrap: true,
        cell: (row) => <Status value={row.state} tone={targetStateTone(row.state)} />,
      },
      {
        id: "last_scrape_duration_ms",
        header: copy.targetsColLatency,
        numeric: true,
        accessor: (row) => row.last_scrape_duration_ms,
        sortValue: (row) =>
          Number.isFinite(row.last_scrape_duration_ms) ? row.last_scrape_duration_ms : -1,
        cell: (row) => (
          <span className="font-mono text-xs tabular-nums text-ink">
            {Number.isFinite(row.last_scrape_duration_ms)
              ? `${row.last_scrape_duration_ms.toFixed(1)} ms`
              : "—"}
          </span>
        ),
      },
      {
        id: "last_error",
        header: copy.targetsColError,
        accessor: (row) => row.last_error,
        sortValue: (row) => row.last_error,
        hideBelow: "md",
        truncate: true,
        cell: (row) =>
          row.last_error ? (
            <span className="font-mono text-xs text-danger-ink" title={row.last_error}>
              {row.last_error}
            </span>
          ) : (
            <span className="text-muted">—</span>
          ),
      },
    ],
    [
      copy.targetsColEndpoint,
      copy.targetsColError,
      copy.targetsColInstance,
      copy.targetsColJob,
      copy.targetsColLatency,
      copy.targetsColState,
    ],
  )

  return (
    <Card
      data-testid="scrape-targets-panel"
      className="min-w-0 border-line bg-panel shadow-panel"
    >
      <CardHeader className="flex flex-col gap-3 border-b border-line px-4 py-3 sm:flex-row sm:items-center sm:justify-between">
        <div className="min-w-0">
          <h2 className="text-sm font-semibold text-ink">{copy.targetsHeading}</h2>
          <p className="text-xs tabular-nums text-muted" data-testid="scrape-targets-summary">
            {summaryText}
          </p>
        </div>

        <div
          className="flex flex-wrap items-center gap-1"
          role="group"
          aria-label={copy.targetsHeading}
        >
          {filterPills.map((pill) => {
            const active = filter === pill.id
            return (
              <button
                key={pill.id}
                type="button"
                aria-pressed={active}
                data-testid={`targets-filter-${pill.id}`}
                onClick={() => setFilter(pill.id)}
                className={`inline-flex h-7 items-center gap-1.5 rounded-md border px-2.5 text-xs font-medium tabular-nums transition-colors ${
                  active
                    ? "border-accent bg-accent-soft text-accent"
                    : "border-line bg-panel-inset text-muted hover:text-ink"
                }`}
              >
                <span>{pill.label}</span>
                <span
                  className={`font-mono text-[11px] tabular-nums ${
                    pill.id === "down" && pill.count > 0 && !active
                      ? "text-danger-ink"
                      : "opacity-80"
                  }`}
                >
                  {pill.count}
                </span>
              </button>
            )
          })}
        </div>
      </CardHeader>

      <CardContent className="space-y-3 p-4">
        {error ? (
          <div
            role="alert"
            className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-danger/25 bg-danger-soft px-3 py-2 text-xs text-danger-ink"
          >
            <span>{error}</span>
            <Button type="button" variant="secondary" size="small" onClick={onRetry}>
              {copy.diagRetry}
            </Button>
          </div>
        ) : null}

        <DataTable
          columns={columns}
          rows={rows}
          rowKey={(row) => row.rowKey}
          density="compact"
          searchable
          loading={loading}
          emptyTitle={copy.targetsEmpty}
          data-testid="scrape-targets-table"
        />
      </CardContent>
    </Card>
  )
}
