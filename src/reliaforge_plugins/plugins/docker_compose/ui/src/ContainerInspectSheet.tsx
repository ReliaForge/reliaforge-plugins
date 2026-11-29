import {
  Badge,
  LogViewer,
  RelativeTime,
  Sheet,
  StatePanel,
  Status,
  TerminalPane,
  apiFetch,
  createWebSocketUrl,
  useLocale,
  type LogLine,
} from "@reliaforge/plugin-sdk"
import { Activity, ScrollText, Terminal } from "lucide-react"
import { useCallback, useEffect, useMemo, useState } from "react"
import { getDockerCopy } from "./i18n"
import type {
  DockerContainer,
  DockerContainerDetailResponse,
  DockerLogsResponse,
} from "./types"

export type ContainerSheetTab = "overview" | "logs" | "exec"

const EXEC_SHELLS = ["/bin/sh", "/bin/bash", "/bin/ash"] as const

function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes)) return "—"
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 ** 2) return `${(bytes / 1024).toFixed(1)} KiB`
  if (bytes < 1024 ** 3) return `${(bytes / 1024 ** 2).toFixed(1)} MiB`
  return `${(bytes / 1024 ** 3).toFixed(2)} GiB`
}

function parseDockerLogSse(event: MessageEvent<string>): LogLine | null {
  if (!event.data) return null
  try {
    const parsed = JSON.parse(event.data) as {
      timestamp?: unknown
      stream?: unknown
      message?: unknown
    }
    const text = typeof parsed.message === "string" ? parsed.message : event.data
    const stream = typeof parsed.stream === "string" ? parsed.stream : undefined
    return {
      timestamp: typeof parsed.timestamp === "string" ? parsed.timestamp : undefined,
      source: stream,
      level: stream === "stderr" ? "error" : undefined,
      message: text,
    }
  } catch {
    return { message: event.data }
  }
}

function OverviewPanel({
  detail,
  copy,
}: {
  detail: DockerContainerDetailResponse
  copy: ReturnType<typeof getDockerCopy>
}) {
  const labelEntries = Object.entries(detail.labels)
  return (
    <div data-testid="docker-container-overview" className="space-y-4">
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
        <div className="rounded-md border border-line bg-panel-inset px-3 py-2">
          <div className="text-[11px] text-muted">{copy.statCpu}</div>
          <div className="mt-1 font-mono text-sm font-semibold text-ink tabular-nums">
            {detail.cpu_percent !== null ? `${detail.cpu_percent.toFixed(1)}%` : copy.noMetrics}
          </div>
        </div>
        <div className="rounded-md border border-line bg-panel-inset px-3 py-2">
          <div className="text-[11px] text-muted">{copy.statMem}</div>
          <div className="mt-1 font-mono text-sm font-semibold text-ink tabular-nums">
            {detail.mem_usage_bytes !== null
              ? `${formatBytes(detail.mem_usage_bytes)}${detail.mem_percent !== null ? ` (${detail.mem_percent.toFixed(0)}%)` : ""}`
              : copy.noMetrics}
          </div>
        </div>
        <div className="rounded-md border border-line bg-panel-inset px-3 py-2">
          <div className="text-[11px] text-muted">{copy.statNet}</div>
          <div className="mt-1 font-mono text-xs font-semibold text-ink tabular-nums">
            {detail.net_rx_bytes !== null && detail.net_tx_bytes !== null
              ? `↓${formatBytes(detail.net_rx_bytes)} ↑${formatBytes(detail.net_tx_bytes)}`
              : copy.noMetrics}
          </div>
        </div>
        <div className="rounded-md border border-line bg-panel-inset px-3 py-2">
          <div className="text-[11px] text-muted">{copy.statPids}</div>
          <div className="mt-1 font-mono text-sm font-semibold text-ink tabular-nums">
            {detail.pids !== null ? detail.pids : "—"}
          </div>
        </div>
        <div className="rounded-md border border-line bg-panel-inset px-3 py-2">
          <div className="text-[11px] text-muted">{copy.statRestarts}</div>
          <div className="mt-1 font-mono text-sm font-semibold text-ink tabular-nums">
            {detail.restart_count}
          </div>
        </div>
        <div className="rounded-md border border-line bg-panel-inset px-3 py-2">
          <div className="text-[11px] text-muted">{copy.statStarted}</div>
          <div className="mt-1 text-xs font-medium text-ink">
            <RelativeTime value={detail.started_at || detail.created_at} />
          </div>
        </div>
      </div>

      <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
        <section className="rounded-md border border-line bg-panel p-3 space-y-2">
          <h3 className="text-xs font-semibold text-ink">{copy.sectionNetworks}</h3>
          {detail.networks.length === 0 ? (
            <p className="text-xs text-muted">{copy.noNetworks}</p>
          ) : (
            <div className="space-y-1.5 text-xs">
              {detail.networks.map((net) => (
                <div
                  key={net.name}
                  className="flex items-center justify-between gap-2 rounded bg-panel-inset px-2.5 py-1.5"
                >
                  <span className="font-medium text-ink">{net.name}</span>
                  <span className="font-mono text-muted tabular-nums">
                    {net.ip_address || "—"}
                  </span>
                </div>
              ))}
            </div>
          )}
        </section>

        <section className="rounded-md border border-line bg-panel p-3 space-y-2">
          <h3 className="text-xs font-semibold text-ink">{copy.sectionMounts}</h3>
          {detail.mounts.length === 0 ? (
            <p className="text-xs text-muted">{copy.noMounts}</p>
          ) : (
            <div className="space-y-1.5 text-xs">
              {detail.mounts.map((mount, idx) => (
                <div
                  key={`${mount.destination}-${idx}`}
                  className="flex items-center justify-between gap-2 rounded bg-panel-inset px-2.5 py-1.5"
                >
                  <span className="truncate font-mono text-ink">
                    {mount.source ? `${mount.source} → ${mount.destination}` : mount.destination}
                  </span>
                  <Badge tone={mount.rw ? "neutral" : "info"}>
                    {mount.rw ? copy.readWrite : copy.readOnlyMount}
                  </Badge>
                </div>
              ))}
            </div>
          )}
        </section>
      </div>

      <section className="rounded-md border border-line bg-panel p-3 space-y-2">
        <h3 className="text-xs font-semibold text-ink">{copy.sectionEnvKeys}</h3>
        {detail.env_keys.length === 0 ? (
          <p className="text-xs text-muted">{copy.noEnvKeys}</p>
        ) : (
          <div className="flex flex-wrap gap-1.5">
            {detail.env_keys.map((key) => (
              <span
                key={key}
                className="rounded border border-line bg-panel-inset px-2 py-0.5 font-mono text-xs text-ink"
              >
                {key}
              </span>
            ))}
          </div>
        )}
      </section>

      <section className="rounded-md border border-line bg-panel p-3 space-y-2">
        <h3 className="text-xs font-semibold text-ink">{copy.sectionLabels}</h3>
        {labelEntries.length === 0 ? (
          <p className="text-xs text-muted">{copy.noLabels}</p>
        ) : (
          <div className="flex flex-wrap gap-1.5">
            {labelEntries.map(([key, val]) => (
              <span
                key={key}
                className="rounded border border-line bg-panel-inset px-2 py-0.5 font-mono text-[11px] text-muted"
              >
                {key}={val}
              </span>
            ))}
          </div>
        )}
      </section>
    </div>
  )
}

function ContainerInspectSheetInner({
  container,
  tab,
  onTabChange,
}: {
  container: DockerContainer
  tab: ContainerSheetTab
  onTabChange: (tab: ContainerSheetTab) => void
}) {
  const { locale } = useLocale()
  const copy = getDockerCopy(locale)

  const [detail, setDetail] = useState<DockerContainerDetailResponse | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState<string | null>(null)

  const [tailLines, setTailLines] = useState(200)
  const [timestamps, setTimestamps] = useState(true)
  const [streaming, setStreaming] = useState(true)
  const [snapshotLines, setSnapshotLines] = useState<LogLine[]>([])
  const [logsLoading, setLogsLoading] = useState(false)
  const [logsError, setLogsError] = useState<string | null>(null)
  const [shell, setShell] = useState<string>("/bin/sh")

  const loadDetail = useCallback(async () => {
    setDetailLoading(true)
    setDetailError(null)
    try {
      const payload = await apiFetch<DockerContainerDetailResponse>(
        `/plugins/docker_compose/containers/${encodeURIComponent(container.id)}`,
      )
      setDetail(payload)
    } catch (err) {
      setDetailError(err instanceof Error ? err.message : copy.detailError)
    } finally {
      setDetailLoading(false)
    }
  }, [container.id, copy.detailError])

  const loadLogsSnapshot = useCallback(async () => {
    setLogsLoading(true)
    setLogsError(null)
    try {
      const params = new URLSearchParams({
        tail: String(tailLines),
        timestamps: String(timestamps),
      })
      const payload = await apiFetch<DockerLogsResponse>(
        `/plugins/docker_compose/containers/${encodeURIComponent(container.id)}/logs?${params.toString()}`,
      )
      setSnapshotLines(
        payload.lines.map((line, idx) => ({
          id: `${idx}`,
          timestamp: line.timestamp ?? undefined,
          source: line.stream,
          level: line.stream === "stderr" ? "error" : undefined,
          message: line.message,
        })),
      )
    } catch (err) {
      setLogsError(err instanceof Error ? err.message : copy.errorFallback)
    } finally {
      setLogsLoading(false)
    }
  }, [container.id, copy.errorFallback, tailLines, timestamps])

  useEffect(() => {
    if (tab === "overview") {
      void loadDetail()
    }
  }, [loadDetail, tab])

  useEffect(() => {
    if (tab === "logs" && !streaming) {
      void loadLogsSnapshot()
    }
  }, [loadLogsSnapshot, streaming, tab])

  const streamUrl = useMemo(() => {
    if (tab !== "logs" || !streaming) return undefined
    const params = new URLSearchParams({
      tail: String(tailLines),
      timestamps: timestamps ? "true" : "false",
    })
    return `/plugins/docker_compose/containers/${encodeURIComponent(container.id)}/logs/stream?${params.toString()}`
  }, [container.id, streaming, tab, tailLines, timestamps])

  const connection = useMemo(() => {
    if (tab !== "exec" || !container.exec_allowed) return null
    const params = new URLSearchParams({ shell })
    return {
      wsUrl: createWebSocketUrl(
        `/plugins/docker_compose/ws/containers/${encodeURIComponent(container.id)}/exec?${params.toString()}`,
      ),
    }
  }, [container.exec_allowed, container.id, shell, tab])

  return (
    <div data-rf-plugin="docker_compose" className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line">
        <div className="flex items-center gap-1" role="tablist">
          <button
            type="button"
            role="tab"
            aria-selected={tab === "overview"}
            onClick={() => onTabChange("overview")}
            className={`-mb-px inline-flex items-center gap-1.5 border-b-2 px-3 py-2 text-xs font-medium transition-colors ${
              tab === "overview" ? "border-accent text-ink" : "border-transparent text-muted hover:text-ink"
            }`}
          >
            <Activity className="h-3.5 w-3.5" aria-hidden="true" />
            <span>{copy.sheetOverview}</span>
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === "logs"}
            onClick={() => onTabChange("logs")}
            className={`-mb-px inline-flex items-center gap-1.5 border-b-2 px-3 py-2 text-xs font-medium transition-colors ${
              tab === "logs" ? "border-accent text-ink" : "border-transparent text-muted hover:text-ink"
            }`}
          >
            <ScrollText className="h-3.5 w-3.5" aria-hidden="true" />
            <span>{copy.sheetLogs}</span>
          </button>
          {container.exec_allowed ? (
            <button
              type="button"
              role="tab"
              aria-selected={tab === "exec"}
              onClick={() => onTabChange("exec")}
              className={`-mb-px inline-flex items-center gap-1.5 border-b-2 px-3 py-2 text-xs font-medium transition-colors ${
                tab === "exec" ? "border-accent text-ink" : "border-transparent text-muted hover:text-ink"
              }`}
            >
              <Terminal className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{copy.sheetExec}</span>
            </button>
          ) : null}
        </div>

        {tab === "logs" ? (
          <div className="flex flex-wrap items-center gap-2 pb-1.5 text-xs">
            <label className="inline-flex items-center gap-1.5">
              <span className="text-muted">{copy.tailLinesLabel}</span>
              <select
                aria-label={copy.tailLinesLabel}
                value={tailLines}
                onChange={(e) => setTailLines(Number(e.target.value))}
                className="rounded border border-line bg-panel px-2 py-1 text-xs tabular-nums text-ink"
              >
                {[100, 200, 500, 1000].map((n) => (
                  <option key={n} value={n}>
                    {n}
                  </option>
                ))}
              </select>
            </label>
            <label className="inline-flex items-center gap-1.5 text-muted">
              <input
                type="checkbox"
                checked={timestamps}
                onChange={(e) => setTimestamps(e.target.checked)}
              />
              <span>{copy.timestampsToggle}</span>
            </label>
            <label className="inline-flex items-center gap-1.5 text-muted">
              <input
                type="checkbox"
                checked={streaming}
                onChange={(e) => setStreaming(e.target.checked)}
              />
              <span>{copy.liveStreamToggle}</span>
            </label>
          </div>
        ) : null}

        {tab === "exec" && container.exec_allowed ? (
          <div className="flex items-center gap-2 pb-1.5 text-xs">
            <label className="inline-flex items-center gap-1.5">
              <span className="text-muted">{copy.shellLabel}</span>
              <select
                aria-label={copy.shellLabel}
                value={shell}
                onChange={(e) => setShell(e.target.value)}
                className="rounded border border-line bg-panel px-2 py-1 font-mono text-xs text-ink"
              >
                {EXEC_SHELLS.map((sh) => (
                  <option key={sh} value={sh}>
                    {sh}
                  </option>
                ))}
              </select>
            </label>
          </div>
        ) : null}
      </div>

      {tab === "overview" ? (
        detailLoading && !detail ? (
          <StatePanel kind="loading" title={copy.detailLoading} />
        ) : detailError ? (
          <StatePanel
            kind="error"
            title={copy.detailError}
            description={detailError}
            onRetry={loadDetail}
          />
        ) : detail ? (
          <OverviewPanel detail={detail} copy={copy} />
        ) : null
      ) : null}

      {tab === "logs" ? (
        <div data-testid="docker-container-logs-panel">
          <LogViewer
            key={`${container.id}-${timestamps ? "ts" : "nots"}`}
            title={container.name}
            lines={streaming ? [] : snapshotLines}
            streamUrl={streamUrl}
            parseLine={parseDockerLogSse}
            loading={logsLoading}
            error={logsError}
            emptyMessage={copy.logsEmpty}
            defaultShowTimestamps={timestamps}
            downloadFileName={`${container.name}.log`}
          />
        </div>
      ) : null}

      {tab === "exec" && container.exec_allowed ? (
        <div data-testid="docker-container-exec-panel">
          <TerminalPane
            title={`${container.name} (${shell})`}
            connection={connection}
            className="h-[calc(100vh-12rem)] min-h-[460px]"
            minHeight={420}
          />
        </div>
      ) : null}
    </div>
  )
}

export function ContainerInspectSheet({
  container,
  tab,
  onTabChange,
  onClose,
}: {
  container: DockerContainer | null
  tab: ContainerSheetTab
  onTabChange: (tab: ContainerSheetTab) => void
  onClose: () => void
}) {
  return (
    <Sheet
      open={container !== null}
      onClose={onClose}
      title={container ? container.name : ""}
      size="xl"
      data-testid="docker-container-sheet"
      meta={
        container ? (
          <div data-rf-plugin="docker_compose" className="flex flex-wrap items-center gap-2 text-xs">
            <Status value={container.state} />
            <span className="font-mono text-muted">{container.short_id}</span>
            <span className="font-mono text-muted">{container.image}</span>
            {container.project ? (
              <Badge tone="neutral">
                {container.project}
                {container.service ? `/${container.service}` : ""}
              </Badge>
            ) : null}
          </div>
        ) : null
      }
    >
      {container ? (
        <ContainerInspectSheetInner
          key={container.id}
          container={container}
          tab={tab === "exec" && !container.exec_allowed ? "overview" : tab}
          onTabChange={onTabChange}
        />
      ) : null}
    </Sheet>
  )
}
