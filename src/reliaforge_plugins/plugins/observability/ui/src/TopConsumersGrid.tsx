import {
  Button,
  Card,
  CardContent,
  CardHeader,
  PluginLink,
} from "@reliaforge/plugin-sdk"
import { ArrowRight } from "lucide-react"
import type { ObservabilityCopy } from "./i18n"
import type { TopConsumerItem, TopConsumersResponse } from "./types"

export interface TopConsumersGridProps {
  copy: ObservabilityCopy
  data: TopConsumersResponse | null
  loading: boolean
  error: string | null
  onRetry: () => void
}

type ConsumerBoardKey =
  | "memory_pods"
  | "cpu_pods"
  | "pod_restarts_24h"
  | "filesystem_usage"

interface ConsumerBoardConfig {
  key: ConsumerBoardKey
  title: string
}

function getBoardConfigs(copy: ObservabilityCopy): readonly ConsumerBoardConfig[] {
  return [
    {
      key: "memory_pods",
      title: copy.topMemoryPods,
    },
    {
      key: "cpu_pods",
      title: copy.topCpuPods,
    },
    {
      key: "pod_restarts_24h",
      title: copy.topPodRestarts,
    },
    {
      key: "filesystem_usage",
      title: copy.topFilesystemUsage,
    },
  ]
}

function barRatioPct(barRatio: number): number {
  if (!Number.isFinite(barRatio)) return 0
  return Math.max(0, Math.min(100, barRatio * 100))
}

function barFillClass(boardKey: ConsumerBoardKey, item: TopConsumerItem): string {
  if (boardKey === "filesystem_usage") {
    const pct = Number.isFinite(item.value) ? item.value : barRatioPct(item.bar_ratio)
    if (pct >= 90 || item.bar_ratio >= 0.9) return "bg-danger"
    if (pct >= 80 || item.bar_ratio >= 0.8) return "bg-warning"
    return "bg-accent"
  }
  if (boardKey === "pod_restarts_24h") {
    const restarts = Number.isFinite(item.value) ? item.value : 0
    return restarts >= 10 ? "bg-danger" : "bg-accent"
  }
  return "bg-accent"
}

function buildKubernetesDeepLink(boardKey: ConsumerBoardKey, item: TopConsumerItem): string {
  if (boardKey === "filesystem_usage") {
    return `?tab=nodes&q=${encodeURIComponent(item.namespace || item.target)}`
  }
  return item.namespace
    ? `?tab=pods&ns=${encodeURIComponent(item.namespace)}&q=${encodeURIComponent(item.target)}`
    : `?tab=nodes&q=${encodeURIComponent(item.target)}`
}

function ConsumerRow({
  item,
  boardKey,
}: {
  item: TopConsumerItem
  boardKey: ConsumerBoardKey
}) {
  const pct = barRatioPct(item.bar_ratio)
  const fillClass = barFillClass(boardKey, item)
  const linkTo = buildKubernetesDeepLink(boardKey, item)

  return (
    <div className="flex w-full items-center gap-3 px-3.5 py-2 text-xs">
      <span
        className="w-5 shrink-0 text-right font-mono text-[11px] tabular-nums text-muted"
        data-consumer-rank=""
      >
        #{item.rank}
      </span>

      <div className="min-w-0 flex-1">
        <PluginLink
          pluginId="kubernetes"
          to={linkTo}
          title={`${item.namespace ? `${item.namespace}/` : ""}${item.target}`}
          className="block truncate font-mono text-xs font-medium text-ink hover:text-accent hover:underline"
        >
          {item.target}
        </PluginLink>
        <span className="block truncate text-[11px] text-muted">
          {item.namespace || "cluster"}
        </span>
      </div>

      <div
        className="hidden h-1.5 w-20 shrink-0 overflow-hidden rounded-full bg-neutral-soft sm:block"
        data-consumer-bar=""
      >
        <div
          className={`h-full rounded-full ${fillClass}`}
          style={{ width: `${pct}%` }}
        />
      </div>

      <span
        className="w-[4.75rem] shrink-0 text-right font-mono text-xs tabular-nums text-ink"
        data-consumer-value=""
      >
        {item.display_value}
      </span>
    </div>
  )
}

function SkeletonRows() {
  return (
    <>
      {[0, 1, 2].map((idx) => (
        <div
          key={idx}
          aria-hidden="true"
          className="flex w-full items-center gap-3 px-3.5 py-2 text-xs"
        >
          <span className="h-3.5 w-5 shrink-0 animate-pulse rounded bg-neutral-soft" />
          <div className="min-w-0 flex-1 space-y-1">
            <span className="block h-3.5 w-32 max-w-full animate-pulse rounded bg-neutral-soft" />
            <span className="block h-2.5 w-20 animate-pulse rounded bg-neutral-soft" />
          </div>
          <span className="hidden h-1.5 w-20 shrink-0 animate-pulse rounded-full bg-neutral-soft sm:block" />
          <span className="h-3.5 w-[4.75rem] shrink-0 animate-pulse rounded bg-neutral-soft" />
        </div>
      ))}
    </>
  )
}

export function TopConsumersGrid({
  copy,
  data,
  loading,
  error,
  onRetry,
}: TopConsumersGridProps) {
  const boards = getBoardConfigs(copy)

  return (
    <section data-testid="top-consumers-grid" className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-sm font-semibold text-ink">{copy.topConsumersHeading}</h2>
        <PluginLink
          pluginId="kubernetes"
          to=""
          className="inline-flex items-center gap-1 text-xs font-medium text-accent hover:underline"
        >
          <span>{copy.topOpenK8s}</span>
          <ArrowRight className="h-3 w-3" aria-hidden="true" />
        </PluginLink>
      </div>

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

      {!error || data ? (
        <div className="grid gap-4 lg:grid-cols-2">
          {boards.map((board) => {
            const items = data?.[board.key] ?? []
            return (
              <Card
                key={board.key}
                data-testid={`top-consumers-card-${board.key}`}
                className="min-w-0 overflow-hidden border-line bg-panel shadow-panel"
              >
                <CardHeader className="flex items-center justify-between gap-2 border-b border-line px-3.5 py-2.5">
                  <h3 className="truncate text-xs font-semibold text-ink">{board.title}</h3>
                  {items.length > 0 ? (
                    <span className="shrink-0 font-mono text-[11px] tabular-nums text-muted">
                      {items.length}
                    </span>
                  ) : null}
                </CardHeader>

                <CardContent className="divide-y divide-line p-0">
                  {loading && !data ? (
                    <SkeletonRows />
                  ) : items.length === 0 ? (
                    <div className="px-3.5 py-6 text-center text-xs text-muted">
                      {copy.topEmpty}
                    </div>
                  ) : (
                    items.map((item) => (
                      <ConsumerRow
                        key={`${board.key}-${item.rank}-${item.namespace}-${item.target}`}
                        item={item}
                        boardKey={board.key}
                      />
                    ))
                  )}
                </CardContent>
              </Card>
            )
          })}
        </div>
      ) : null}
    </section>
  )
}
