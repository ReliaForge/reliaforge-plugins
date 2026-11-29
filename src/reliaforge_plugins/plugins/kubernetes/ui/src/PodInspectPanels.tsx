import {
  Badge,
  Button,
  LogViewer,
  PluginLink,
  RelativeTime,
  Sheet,
  Status,
  TerminalPane,
  apiFetch,
  createWebSocketUrl,
  useLocale,
  type LogLine,
} from "@reliaforge/plugin-sdk"
import { Activity, AlertTriangle, Check, Copy, FileCode2, GitBranch, ScrollText, Terminal } from "lucide-react"
import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react"
import { getK8sCopy } from "./i18n"
import type {
  K8sContainerDiagnostic,
  K8sContainerLastState,
  K8sEvent,
  K8sManifestResponse,
  K8sPod,
  K8sPodDiagnosticsResponse,
  K8sPodLogsResponse,
  K8sWorkload,
  K8sWorkloadLogsResponse,
} from "./types"
import { formatManifestYaml, terminationBadgeTone, withTarget } from "./urlHelpers"

export type PodInspectTab = "logs" | "diagnostics" | "manifest" | "exec"
type ManifestFormat = "yaml" | "json"

function parseK8sLogSse(event: MessageEvent<string>): LogLine | null {
  if (!event.data) return null
  try {
    const parsed = JSON.parse(event.data) as {
      line?: unknown
      message?: unknown
      timestamp?: unknown
      source?: unknown
    }
    const text = typeof parsed.line === "string"
      ? parsed.line
      : typeof parsed.message === "string"
        ? parsed.message
        : event.data
    const src = typeof parsed.source === "string" && parsed.source ? `[${parsed.source}]` : undefined
    return {
      source: src,
      timestamp: typeof parsed.timestamp === "string" ? parsed.timestamp : undefined,
      message: text,
    }
  } catch {
    return { message: event.data }
  }
}

const EXEC_SHELLS = ["/bin/sh", "/bin/bash", "/bin/ash"] as const

function localizedContainerState(state: string, copy: ReturnType<typeof getK8sCopy>): string {
  if (state === "running") return copy.stateRunning
  if (state === "waiting") return copy.stateWaiting
  if (state === "terminated") return copy.stateTerminated
  return copy.stateUnknown
}

function TerminationStateBox({
  title,
  state,
  copy,
}: {
  title: string
  state: K8sContainerLastState
  copy: ReturnType<typeof getK8sCopy>
}) {
  return (
    <div className="space-y-1 rounded border border-line bg-panel-inset px-2.5 py-2">
      <div className="flex flex-wrap items-center gap-2 text-[11px] font-medium text-muted">
        <span>{title}:</span>
        {state.reason ? (
          <Badge tone={terminationBadgeTone(state.reason, state.exit_code)}>{state.reason}</Badge>
        ) : null}
        {state.exit_code !== null && state.exit_code !== undefined ? (
          <span className="font-mono text-ink">
            {copy.diagExitCode}: {state.exit_code}
          </span>
        ) : null}
        {state.signal !== null && state.signal !== undefined ? (
          <span className="font-mono text-ink">
            {copy.diagSignal}: {state.signal}
          </span>
        ) : null}
        {state.finished_at ? (
          <span className="inline-flex items-center gap-1">
            <span>{copy.diagFinishedAt}:</span>
            <RelativeTime value={state.finished_at} />
          </span>
        ) : null}
      </div>
      {state.message ? (
        <p className="font-mono text-[11px] text-ink">{state.message}</p>
      ) : null}
    </div>
  )
}

function sameTerminationState(
  a: K8sContainerLastState | null | undefined,
  b: K8sContainerLastState | null | undefined,
): boolean {
  if (!a || !b) return false
  return (
    a.reason === b.reason
    && a.exit_code === b.exit_code
    && a.signal === b.signal
    && a.finished_at === b.finished_at
    && a.message === b.message
  )
}

function ContainerDiagCard({
  container,
  copy,
  onOpenPrevious,
}: {
  container: K8sContainerDiagnostic
  copy: ReturnType<typeof getK8sCopy>
  onOpenPrevious: (containerName: string) => void
}) {
  const terminated = container.terminated_state ?? null
  const last = container.last_state
  const showLastState = Boolean(
    last && (!terminated || container.restart_count > 0 || !sameTerminationState(last, terminated)),
  )
  const effectiveTerm = terminated ?? last
  const statusValue = container.ready
    ? "healthy"
    : container.state === "waiting"
      ? "warning"
      : container.state === "terminated"
        ? terminationBadgeTone(effectiveTerm?.reason, effectiveTerm?.exit_code) === "danger"
          ? "failed"
          : "stopped"
        : container.state

  return (
    <div className="space-y-2 rounded-lg border border-line bg-panel p-3 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-mono font-semibold text-ink">{container.name}</span>
          <Status
            value={statusValue}
            label={localizedContainerState(container.state, copy)}
          />
          <Badge tone={container.restart_count > 0 ? "warning" : "neutral"}>
            {copy.colRestarts}: {container.restart_count}
          </Badge>
        </div>
        {container.has_previous_logs ? (
          <Button
            type="button"
            variant="secondary"
            size="small"
            onClick={() => onOpenPrevious(container.name)}
          >
            <ScrollText className="h-3.5 w-3.5" aria-hidden="true" />
            <span>{copy.diagViewPrevLogs}</span>
          </Button>
        ) : null}
      </div>

      {container.waiting_reason ? (
        <div className="rounded border border-warning/30 bg-warning-soft px-2.5 py-1.5 text-warning-ink">
          <span className="font-mono font-semibold">{container.waiting_reason}</span>
          {container.waiting_message ? (
            <span className="ml-2">{container.waiting_message}</span>
          ) : null}
        </div>
      ) : null}

      {terminated ? (
        <TerminationStateBox title={copy.diagTerminated} state={terminated} copy={copy} />
      ) : null}

      {showLastState && last ? (
        <TerminationStateBox title={copy.diagLastTermination} state={last} copy={copy} />
      ) : null}
    </div>
  )
}

function PodDiagnosticsPanel({
  pod,
  target,
  onOpenPreviousLogs,
}: {
  pod: K8sPod
  target: string
  onOpenPreviousLogs: (containerName?: string) => void
}) {
  const { locale } = useLocale()
  const copy = getK8sCopy(locale)
  const [diag, setDiag] = useState<K8sPodDiagnosticsResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let active = true
    setLoading(true)
    setError(null)
    void apiFetch<K8sPodDiagnosticsResponse>(
      withTarget(
        `/plugins/kubernetes/pods/${encodeURIComponent(pod.namespace)}/${encodeURIComponent(pod.name)}/diagnostics`,
        target,
      ),
    )
      .then((res) => {
        if (active) setDiag(res)
      })
      .catch((err: unknown) => {
        if (active) setError(err instanceof Error ? err.message : copy.errorFallback)
      })
      .finally(() => {
        if (active) setLoading(false)
      })
    return () => {
      active = false
    }
  }, [copy.errorFallback, pod.name, pod.namespace, target])

  if (loading) {
    return <p className="text-xs text-muted">{copy.diagLoading}</p>
  }
  if (error) {
    return (
      <p role="alert" className="rounded-md bg-danger-soft px-3 py-2 text-xs text-danger-ink">
        {error}
      </p>
    )
  }
  if (!diag) return null

  return (
    <div data-testid="k8s-pod-diagnostics-panel" className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-line bg-panel px-3 py-2 text-xs">
        <div className="flex flex-wrap items-center gap-2">
          <Status value={diag.phase} />
          <span className="font-mono text-muted">
            {copy.colRestarts}: <strong className="text-ink">{diag.restart_count}</strong>
          </span>
          {diag.node_name ? <span className="font-mono text-muted">{diag.node_name}</span> : null}
        </div>
        {diag.has_previous_logs ? (
          <Button
            type="button"
            variant="primary"
            size="small"
            onClick={() => onOpenPreviousLogs(diag.containers[0]?.name)}
          >
            <ScrollText className="h-3.5 w-3.5" aria-hidden="true" />
            <span>{copy.diagViewPrevLogs}</span>
          </Button>
        ) : null}
      </div>

      <div className="space-y-2">
        <h3 className="text-xs font-semibold text-muted">{copy.diagContainers}</h3>
        {diag.containers.map((container) => (
          <ContainerDiagCard
            key={container.name}
            container={container}
            copy={copy}
            onOpenPrevious={(cName) => onOpenPreviousLogs(cName)}
          />
        ))}
      </div>

      <div className="space-y-2">
        <h3 className="text-xs font-semibold text-muted">{copy.diagProbeEvents}</h3>
        {diag.probe_events.length === 0 ? (
          <p className="rounded-md border border-line bg-panel px-3 py-2 text-xs text-muted">
            {copy.diagNoProbeEvents}
          </p>
        ) : (
          <div className="space-y-1.5">
            {diag.probe_events.map((ev, idx) => (
              <div
                key={`${ev.reason}-${ev.last_seen}-${idx}`}
                className="rounded-md border border-warning/30 bg-warning-soft px-3 py-2 text-xs text-warning-ink"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="inline-flex items-center gap-1.5 font-semibold">
                    <AlertTriangle className="h-3.5 w-3.5" aria-hidden="true" />
                    <span>{ev.reason}</span>
                    <Badge tone="warning">x{ev.count}</Badge>
                  </span>
                  <RelativeTime value={ev.last_seen} className="text-[11px]" />
                </div>
                <p className="mt-1 text-ink">{ev.message}</p>
              </div>
            ))}
          </div>
        )}
      </div>

      <div className="space-y-2">
        <h3 className="text-xs font-semibold text-muted">{copy.diagRecentEvents}</h3>
        {diag.recent_events.length === 0 ? (
          <p className="rounded-md border border-line bg-panel px-3 py-2 text-xs text-muted">
            {copy.diagNoEvents}
          </p>
        ) : (
          <div className="space-y-1.5">
            {diag.recent_events.map((ev, idx) => (
              <div
                key={`${ev.reason}-${ev.last_seen}-${idx}`}
                className="flex flex-wrap items-start justify-between gap-2 rounded-md border border-line bg-panel px-3 py-2 text-xs"
              >
                <div className="space-y-0.5">
                  <div className="flex items-center gap-2">
                    <Status value={ev.type} />
                    <span className="font-semibold text-ink">{ev.reason}</span>
                    <span className="font-mono text-[11px] text-muted">x{ev.count}</span>
                  </div>
                  <p className="text-muted">{ev.message}</p>
                </div>
                <RelativeTime value={ev.last_seen} className="text-[11px] text-muted" />
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}

function ManifestFormatControls({
  format,
  onFormatChange,
  copied,
  onCopy,
  copy,
}: {
  format: ManifestFormat
  onFormatChange: (fmt: ManifestFormat) => void
  copied: boolean
  onCopy: () => void
  copy: ReturnType<typeof getK8sCopy>
}) {
  return (
    <div className="flex items-center gap-2">
      <div
        role="group"
        aria-label={copy.manifestFormatLabel}
        className="inline-flex rounded-md border border-line bg-panel p-0.5"
      >
        {(["yaml", "json"] as const).map((fmt) => (
          <button
            key={fmt}
            type="button"
            aria-pressed={format === fmt}
            onClick={() => onFormatChange(fmt)}
            className={`rounded px-2 py-0.5 font-mono text-[11px] font-medium uppercase transition-colors ${
              format === fmt ? "bg-accent-soft text-accent" : "text-muted hover:text-ink"
            }`}
          >
            {fmt.toUpperCase()}
          </button>
        ))}
      </div>
      <Button type="button" variant="secondary" size="small" onClick={onCopy}>
        {copied ? <Check className="h-3.5 w-3.5 text-accent" aria-hidden="true" /> : <Copy className="h-3.5 w-3.5" aria-hidden="true" />}
        <span>{copied ? copy.copiedJson : copy.copyJson}</span>
      </Button>
    </div>
  )
}

function ManifestCodeView({
  manifest,
  loading,
  error,
  displayText,
  copy,
}: {
  manifest: K8sManifestResponse | null
  loading: boolean
  error: string | null
  displayText: string
  copy: ReturnType<typeof getK8sCopy>
}) {
  const realRedacted = useMemo(
    () => (manifest?.redacted_fields ?? []).filter((field) => field !== "metadata.managedFields"),
    [manifest?.redacted_fields],
  )

  return (
    <div data-rf-plugin="kubernetes" className="space-y-3">
      {loading ? <p className="text-xs text-muted">{copy.loadingTitle}</p> : null}
      {error ? (
        <p role="alert" className="rounded-md bg-danger-soft px-3 py-2 text-xs text-danger-ink">
          {error}
        </p>
      ) : null}
      {realRedacted.length > 0 ? (
        <div className="rounded-md border border-warning/25 bg-warning-soft px-3 py-2 text-xs text-warning-ink">
          <span className="font-semibold">{copy.redactedNotice}: </span>
          <span className="font-mono">{realRedacted.join(", ")}</span>
        </div>
      ) : null}
      {manifest ? (
        <pre className="overflow-auto rounded-md border border-line bg-panel-inset p-4 font-mono text-xs leading-5 text-ink tabular-nums">
          {displayText}
        </pre>
      ) : null}
    </div>
  )
}

function PodManifestPanel({ pod, target }: { pod: K8sPod; target: string }) {
  const { locale } = useLocale()
  const copy = getK8sCopy(locale)
  const [manifest, setManifest] = useState<K8sManifestResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [format, setFormat] = useState<ManifestFormat>("yaml")
  const [copied, setCopied] = useState(false)

  useEffect(() => {
    let active = true
    setLoading(true)
    setError(null)
    void apiFetch<K8sManifestResponse>(
      withTarget(
        `/plugins/kubernetes/resources/Pod/${encodeURIComponent(pod.namespace)}/${encodeURIComponent(pod.name)}/manifest`,
        target,
      ),
    )
      .then((res) => {
        if (active) setManifest(res)
      })
      .catch((err: unknown) => {
        if (active) setError(err instanceof Error ? err.message : copy.errorFallback)
      })
      .finally(() => {
        if (active) setLoading(false)
      })
    return () => {
      active = false
    }
  }, [copy.errorFallback, pod.name, pod.namespace, target])

  const displayText = useMemo(() => {
    if (!manifest) return ""
    return format === "yaml"
      ? formatManifestYaml(manifest.manifest)
      : JSON.stringify(manifest.manifest, null, 2)
  }, [format, manifest])

  const handleCopy = async () => {
    if (!displayText || !navigator?.clipboard?.writeText) return
    try {
      await navigator.clipboard.writeText(displayText)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1500)
    } catch {
      // Clipboard write unavailable
    }
  }

  return (
    <div data-testid="k8s-pod-manifest-panel" className="space-y-3">
      {manifest ? (
        <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted">
          <span>{copy.managedFieldsHidden}</span>
          <ManifestFormatControls
            format={format}
            onFormatChange={setFormat}
            copied={copied}
            onCopy={() => void handleCopy()}
            copy={copy}
          />
        </div>
      ) : null}
      <ManifestCodeView
        manifest={manifest}
        loading={loading}
        error={error}
        displayText={displayText}
        copy={copy}
      />
    </div>
  )
}

function PodInspectSheetInner({
  pod,
  tab,
  target,
  onTabChange,
}: {
  pod: K8sPod
  tab: PodInspectTab
  target: string
  onTabChange: (tab: PodInspectTab) => void
}) {
  const { locale } = useLocale()
  const copy = getK8sCopy(locale)
  const isTerminatedPod = pod.phase === "Failed" || pod.phase === "Succeeded"

  const [container, setContainer] = useState(pod.containers[0] ?? "")
  const [previous, setPrevious] = useState(false)
  const [tailLines, setTailLines] = useState(200)
  const [streaming, setStreaming] = useState(!isTerminatedPod)
  const [snapshotLines, setSnapshotLines] = useState<LogLine[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [shell, setShell] = useState<string>("/bin/sh")

  useEffect(() => {
    setStreaming(!isTerminatedPod)
  }, [isTerminatedPod, pod.name, pod.namespace])

  useEffect(() => {
    if (pod.containers.length > 0 && !pod.containers.includes(container)) {
      setContainer(pod.containers[0])
    }
  }, [container, pod.containers])

  const queryParams = useMemo(() => {
    const params = new URLSearchParams()
    if (container) params.set("container", container)
    params.set("tail_lines", String(tailLines))
    params.set("previous", String(previous))
    return params.toString()
  }, [container, previous, tailLines])

  const loadSnapshot = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const data = await apiFetch<K8sPodLogsResponse>(
        withTarget(
          `/plugins/kubernetes/pods/${encodeURIComponent(pod.namespace)}/${encodeURIComponent(pod.name)}/logs?${queryParams}`,
          target,
        ),
      )
      setSnapshotLines(data.lines.map((line, idx) => ({ id: `${idx}`, message: line })))
    } catch (err) {
      setError(err instanceof Error ? err.message : copy.errorFallback)
    } finally {
      setLoading(false)
    }
  }, [copy.errorFallback, pod.name, pod.namespace, queryParams, target])

  useEffect(() => {
    if (tab === "logs" && !streaming) {
      void loadSnapshot()
    }
  }, [loadSnapshot, streaming, tab])

  const streamUrl = tab === "logs" && streaming
    ? withTarget(
        `/plugins/kubernetes/pods/${encodeURIComponent(pod.namespace)}/${encodeURIComponent(pod.name)}/logs/stream?${queryParams}`,
        target,
      )
    : undefined

  const connection = useMemo(() => {
    if (tab !== "exec" || !pod.exec_allowed) return null
    const params = new URLSearchParams()
    if (container) params.set("container", container)
    params.set("shell", shell)
    return {
      wsUrl: createWebSocketUrl(
        withTarget(
          `/plugins/kubernetes/ws/pods/${encodeURIComponent(pod.namespace)}/${encodeURIComponent(pod.name)}/exec?${params.toString()}`,
          target,
        ),
      ),
    }
  }, [container, pod.exec_allowed, pod.name, pod.namespace, shell, tab, target])

  const openPreviousLogs = useCallback(
    (selectedContainer?: string) => {
      if (selectedContainer) setContainer(selectedContainer)
      setPrevious(true)
      setStreaming(false)
      onTabChange("logs")
    },
    [onTabChange],
  )

  return (
    <div data-rf-plugin="kubernetes" className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line">
        <div className="flex items-center gap-1" role="tablist">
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
            <span>{copy.tabLogs}</span>
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === "diagnostics"}
            onClick={() => onTabChange("diagnostics")}
            className={`-mb-px inline-flex items-center gap-1.5 border-b-2 px-3 py-2 text-xs font-medium transition-colors ${
              tab === "diagnostics" ? "border-accent text-ink" : "border-transparent text-muted hover:text-ink"
            }`}
          >
            <Activity className="h-3.5 w-3.5" aria-hidden="true" />
            <span>{copy.tabDiagnostics}</span>
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === "manifest"}
            onClick={() => onTabChange("manifest")}
            className={`-mb-px inline-flex items-center gap-1.5 border-b-2 px-3 py-2 text-xs font-medium transition-colors ${
              tab === "manifest" ? "border-accent text-ink" : "border-transparent text-muted hover:text-ink"
            }`}
          >
            <FileCode2 className="h-3.5 w-3.5" aria-hidden="true" />
            <span>{copy.tabPodManifest}</span>
          </button>
          {pod.exec_allowed ? (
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
              <span>{copy.tabExec}</span>
            </button>
          ) : null}
        </div>

        {tab === "logs" || tab === "exec" ? (
          <div className="flex flex-wrap items-center gap-2 pb-1.5 text-xs">
            <label className="inline-flex items-center gap-1.5">
              <span className="text-muted">{copy.containerLabel}</span>
              <select
                aria-label={copy.containerLabel}
                value={container}
                onChange={(e) => setContainer(e.target.value)}
                className="rounded border border-line bg-panel px-2 py-1 font-mono text-xs text-ink"
              >
                {pod.containers.map((c) => (
                  <option key={c} value={c}>
                    {c}
                  </option>
                ))}
              </select>
            </label>

            {tab === "logs" ? (
              <>
                <label className="inline-flex items-center gap-1.5">
                  <span className="text-muted">{copy.tailLinesLabel}</span>
                  <select
                    aria-label={copy.tailLinesLabel}
                    value={tailLines}
                    onChange={(e) => setTailLines(Number(e.target.value))}
                    className="rounded border border-line bg-panel px-2 py-1 text-xs tabular-nums text-ink"
                  >
                    {[100, 200, 500, 1000, 2000].map((n) => (
                      <option key={n} value={n}>
                        {n}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="inline-flex items-center gap-1.5 text-muted">
                  <input
                    type="checkbox"
                    checked={previous}
                    onChange={(e) => setPrevious(e.target.checked)}
                  />
                  <span>{copy.previousToggle}</span>
                </label>
                <label className="inline-flex items-center gap-1.5 text-muted">
                  <input
                    type="checkbox"
                    checked={streaming}
                    onChange={(e) => setStreaming(e.target.checked)}
                  />
                  <span>{copy.liveStreamToggle}</span>
                </label>
              </>
            ) : (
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
            )}
          </div>
        ) : null}
      </div>

      {tab === "logs" ? (
        <div data-testid="k8s-pod-logs-panel">
          <LogViewer
            title={`${pod.name}${container ? ` · ${container}` : ""}`}
            lines={streaming ? [] : snapshotLines}
            streamUrl={streamUrl}
            parseLine={parseK8sLogSse}
            loading={loading}
            error={error}
            emptyMessage={copy.logsEmpty}
            downloadFileName={`${pod.namespace}-${pod.name}.log`}
          />
        </div>
      ) : tab === "diagnostics" ? (
        <PodDiagnosticsPanel pod={pod} target={target} onOpenPreviousLogs={openPreviousLogs} />
      ) : tab === "manifest" ? (
        <PodManifestPanel pod={pod} target={target} />
      ) : (
        <div data-testid="k8s-pod-exec-panel">
          <TerminalPane
            title={`${pod.namespace}/${pod.name} (${shell})`}
            connection={connection}
            className="h-[calc(100vh-11.5rem)] min-h-[480px]"
            minHeight={420}
          />
        </div>
      )}
    </div>
  )
}

export function PodInspectSheet({
  pod,
  tab,
  target,
  onTabChange,
  onClose,
}: {
  pod: K8sPod | null
  tab: PodInspectTab
  target: string
  onTabChange: (tab: PodInspectTab) => void
  onClose: () => void
}) {
  return (
    <Sheet
      open={pod !== null}
      onClose={onClose}
      title={pod ? `${pod.namespace}/${pod.name}` : ""}
      size="xl"
      data-testid="k8s-pod-inspect-sheet"
      meta={
        pod ? (
          <div data-rf-plugin="kubernetes" className="flex flex-wrap items-center gap-2">
            <Status value={pod.phase} />
            {pod.node_name ? <span className="font-mono text-xs">{pod.node_name}</span> : null}
            {pod.pod_ip ? <span className="font-mono text-xs tabular-nums">{pod.pod_ip}</span> : null}
          </div>
        ) : null
      }
    >
      {pod ? (
        <PodInspectSheetInner
          key={`${target}:${pod.namespace}/${pod.name}`}
          pod={pod}
          tab={tab === "exec" && !pod.exec_allowed ? "logs" : tab}
          target={target}
          onTabChange={onTabChange}
        />
      ) : null}
    </Sheet>
  )
}

function WorkloadLogsSheetInner({
  workload,
  target,
}: {
  workload: K8sWorkload
  target: string
}) {
  const { locale } = useLocale()
  const copy = getK8sCopy(locale)
  const [tailLines, setTailLines] = useState(100)
  const [maxPods, setMaxPods] = useState(8)
  const [previous, setPrevious] = useState(false)
  const [streaming, setStreaming] = useState(true)
  const [snapshotLines, setSnapshotLines] = useState<LogLine[]>([])
  const [matchedPods, setMatchedPods] = useState<string[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const queryParams = useMemo(() => {
    const params = new URLSearchParams()
    params.set("tail_lines", String(tailLines))
    params.set("max_pods", String(maxPods))
    params.set("previous", String(previous))
    return params.toString()
  }, [maxPods, previous, tailLines])

  const loadSnapshot = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const data = await apiFetch<K8sWorkloadLogsResponse>(
        withTarget(
          `/plugins/kubernetes/workloads/${encodeURIComponent(workload.kind)}/${encodeURIComponent(workload.namespace)}/${encodeURIComponent(workload.name)}/logs?${queryParams}`,
          target,
        ),
      )
      setMatchedPods(data.pods)
      setSnapshotLines(
        data.lines.map((entry, idx) => ({
          id: `${entry.pod}-${idx}`,
          source: `[${entry.source}]`,
          message: entry.line,
        })),
      )
    } catch (err) {
      setError(err instanceof Error ? err.message : copy.errorFallback)
    } finally {
      setLoading(false)
    }
  }, [copy.errorFallback, queryParams, target, workload.kind, workload.name, workload.namespace])

  useEffect(() => {
    if (!streaming) {
      void loadSnapshot()
    }
  }, [loadSnapshot, streaming])

  const streamUrl = streaming
    ? withTarget(
        `/plugins/kubernetes/workloads/${encodeURIComponent(workload.kind)}/${encodeURIComponent(workload.namespace)}/${encodeURIComponent(workload.name)}/logs/stream?${queryParams}`,
        target,
      )
    : undefined

  return (
    <div data-rf-plugin="kubernetes" className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
        <div className="flex flex-wrap items-center gap-2">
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
          <label className="inline-flex items-center gap-1.5">
            <span className="text-muted">{copy.maxPodsLabel}</span>
            <select
              aria-label={copy.maxPodsLabel}
              value={maxPods}
              onChange={(e) => setMaxPods(Number(e.target.value))}
              className="rounded border border-line bg-panel px-2 py-1 text-xs tabular-nums text-ink"
            >
              {[4, 8, 12, 20].map((n) => (
                <option key={n} value={n}>
                  {n}
                </option>
              ))}
            </select>
          </label>
          <label className="inline-flex items-center gap-1.5 text-muted">
            <input
              type="checkbox"
              checked={previous}
              onChange={(e) => setPrevious(e.target.checked)}
            />
            <span>{copy.previousToggle}</span>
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
        {!streaming && matchedPods.length > 0 ? (
          <div className="flex flex-wrap items-center gap-1">
            <span className="text-muted">{copy.workloadPodsActive}:</span>
            {matchedPods.map((podName) => (
              <Badge key={podName} tone="neutral">
                {podName}
              </Badge>
            ))}
          </div>
        ) : null}
      </div>

      <LogViewer
        title={`${workload.kind} ${workload.namespace}/${workload.name}`}
        lines={streaming ? [] : snapshotLines}
        streamUrl={streamUrl}
        parseLine={parseK8sLogSse}
        loading={loading}
        error={error}
        emptyMessage={copy.logsEmpty}
        downloadFileName={`${workload.namespace}-${workload.name}.log`}
      />
    </div>
  )
}

export function WorkloadLogsSheet({
  workload,
  target,
  onClose,
}: {
  workload: K8sWorkload | null
  target: string
  onClose: () => void
}) {
  const { locale } = useLocale()
  const copy = getK8sCopy(locale)

  return (
    <Sheet
      open={workload !== null}
      onClose={onClose}
      title={workload ? `${workload.kind} ${workload.namespace}/${workload.name}` : copy.workloadLogsTitle}
      meta={copy.workloadLogsTitle}
      size="xl"
      data-testid="k8s-workload-logs-sheet"
    >
      {workload ? (
        <WorkloadLogsSheetInner
          key={`${target}:${workload.kind}:${workload.namespace}/${workload.name}`}
          workload={workload}
          target={target}
        />
      ) : null}
    </Sheet>
  )
}

export function ManifestSheet({
  open,
  manifest,
  loading,
  error,
  onClose,
}: {
  open: boolean
  manifest: K8sManifestResponse | null
  loading: boolean
  error: string | null
  onClose: () => void
}) {
  const { locale } = useLocale()
  const copy = getK8sCopy(locale)
  const [format, setFormat] = useState<ManifestFormat>("yaml")
  const [copied, setCopied] = useState(false)

  const displayText = useMemo(() => {
    if (!manifest) return ""
    return format === "yaml"
      ? formatManifestYaml(manifest.manifest)
      : JSON.stringify(manifest.manifest, null, 2)
  }, [format, manifest])

  const handleCopy = async () => {
    if (!displayText || !navigator?.clipboard?.writeText) return
    try {
      await navigator.clipboard.writeText(displayText)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1500)
    } catch {
      // Clipboard write unavailable
    }
  }

  return (
    <Sheet
      open={open}
      onClose={onClose}
      title={manifest ? `${manifest.kind} ${manifest.namespace}/${manifest.name}` : copy.manifestTitle}
      size="xl"
      data-testid="k8s-manifest-drawer"
      meta={
        <div data-rf-plugin="kubernetes" className="flex flex-wrap items-center gap-2 text-xs text-muted">
          <span>{copy.manifestTitle}</span>
          <span aria-hidden="true">·</span>
          <span>{copy.managedFieldsHidden}</span>
        </div>
      }
      actions={
        manifest ? (
          <div data-rf-plugin="kubernetes">
            <ManifestFormatControls
              format={format}
              onFormatChange={setFormat}
              copied={copied}
              onCopy={() => void handleCopy()}
              copy={copy}
            />
          </div>
        ) : null
      }
    >
      <ManifestCodeView
        manifest={manifest}
        loading={loading}
        error={error}
        displayText={displayText}
        copy={copy}
      />
    </Sheet>
  )
}

export function EventDetailSheet({
  event,
  onClose,
  onInspectPod,
}: {
  event: K8sEvent | null
  onClose: () => void
  onInspectPod?: (namespace: string, podName: string) => void
}) {
  const { locale } = useLocale()
  const copy = getK8sCopy(locale)
  const podName = event?.involved_object.startsWith("Pod/")
    ? event.involved_object.slice(4)
    : null

  return (
    <Sheet
      open={event !== null}
      onClose={onClose}
      title={event ? event.reason || copy.eventDetailTitle : copy.eventDetailTitle}
      size="lg"
      data-testid="k8s-event-detail-sheet"
      meta={
        event ? (
          <div data-rf-plugin="kubernetes" className="flex flex-wrap items-center gap-2 text-xs">
            <Status value={event.type} />
            <Badge tone="neutral">{event.namespace}</Badge>
            <Badge tone="neutral">x{event.count}</Badge>
          </div>
        ) : null
      }
      actions={
        event && podName && onInspectPod ? (
          <div data-rf-plugin="kubernetes">
            <Button
              type="button"
              variant="secondary"
              size="small"
              onClick={() => onInspectPod(event.namespace, podName)}
            >
              <ScrollText className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{copy.jumpToPod}</span>
            </Button>
          </div>
        ) : null
      }
    >
      {event ? (
        <div data-rf-plugin="kubernetes" className="space-y-4 text-xs">
          <div className="grid grid-cols-1 gap-2 rounded-lg border border-line bg-panel p-3 sm:grid-cols-2">
            <div>
              <div className="text-[11px] text-muted">{copy.colObject}</div>
              <div className="mt-0.5 font-mono font-medium text-ink">{event.involved_object}</div>
            </div>
            <div>
              <div className="text-[11px] text-muted">{copy.colNamespace}</div>
              <div className="mt-0.5 font-mono font-medium text-ink">{event.namespace}</div>
            </div>
            <div>
              <div className="text-[11px] text-muted">{copy.colCount}</div>
              <div className="mt-0.5 font-mono font-medium tabular-nums text-ink">{event.count}</div>
            </div>
            <div>
              <div className="text-[11px] text-muted">{copy.colLastSeen}</div>
              <div className="mt-0.5 flex flex-wrap items-center gap-1.5 text-ink">
                <RelativeTime value={event.last_seen} />
                {event.last_seen ? (
                  <span className="font-mono text-[11px] text-muted">({event.last_seen})</span>
                ) : null}
              </div>
            </div>
          </div>
          <div className="space-y-1.5">
            <div className="font-semibold text-muted">{copy.colMessage}</div>
            <pre className="whitespace-pre-wrap break-words rounded-md border border-line bg-panel-inset p-3 font-mono text-xs leading-5 text-ink">
              {event.message || "—"}
            </pre>
          </div>
        </div>
      ) : null}
    </Sheet>
  )
}

function ScaleSheetForm({
  workload,
  onSubmit,
  onCancel,
}: {
  workload: K8sWorkload
  onSubmit: (replicas: number) => void
  onCancel: () => void
}) {
  const { locale } = useLocale()
  const copy = getK8sCopy(locale)
  const [rawReplicas, setRawReplicas] = useState(String(workload.desired))
  const [validationError, setValidationError] = useState<string | null>(null)

  const handleSubmit = (event: FormEvent) => {
    event.preventDefault()
    const trimmed = rawReplicas.trim()
    if (!/^\d+$/.test(trimmed)) {
      setValidationError(copy.scaleInvalidError)
      return
    }
    const parsed = Number(trimmed)
    if (!Number.isInteger(parsed) || parsed < 0 || parsed > 100) {
      setValidationError(copy.scaleInvalidError)
      return
    }
    setValidationError(null)
    onSubmit(parsed)
  }

  return (
    <form data-rf-plugin="kubernetes" onSubmit={handleSubmit} className="space-y-4">
      <div className="flex items-center gap-2 text-xs text-muted">
        <Badge tone="neutral">{workload.kind}</Badge>
        <span className="font-mono">{workload.namespace}/{workload.name}</span>
      </div>
      {workload.gitops_managed ? (
        <div className="space-y-1.5 rounded-md border border-warning/30 bg-warning-soft px-3 py-2 text-xs text-warning-ink">
          <p>{copy.argocdWarning.replace("{app}", workload.gitops_app ?? workload.name)}</p>
          <PluginLink
            pluginId="gitops_argocd"
            to={workload.gitops_app ? `?app=${encodeURIComponent(workload.gitops_app)}` : ""}
            className="inline-flex items-center gap-1 font-medium text-ink underline hover:text-accent"
          >
            <GitBranch className="h-3.5 w-3.5" aria-hidden="true" />
            <span>{copy.openArgoCd}</span>
          </PluginLink>
        </div>
      ) : null}
      <label className="block space-y-1.5 text-xs">
        <span className="font-medium text-muted">{copy.scaleReplicasLabel}</span>
        <input
          type="number"
          min={0}
          max={100}
          step={1}
          autoFocus
          value={rawReplicas}
          onChange={(e) => {
            setRawReplicas(e.target.value)
            setValidationError(null)
          }}
          className="w-full rounded-md border border-line bg-panel-inset px-3 py-2 font-mono text-sm tabular-nums text-ink focus:border-accent focus:outline-none focus:ring-2 focus:ring-accent/30"
        />
      </label>
      {validationError ? (
        <p role="alert" className="rounded-md bg-danger-soft px-3 py-2 text-xs text-danger-ink">
          {validationError}
        </p>
      ) : null}
      <div className="flex justify-end gap-2">
        <Button type="button" variant="secondary" size="small" onClick={onCancel}>
          {copy.cancelBtn}
        </Button>
        <Button type="submit" variant="primary" size="small">
          {copy.scaleContinue}
        </Button>
      </div>
    </form>
  )
}

export function ScaleSheet({
  workload,
  onSubmit,
  onCancel,
}: {
  workload: K8sWorkload | null
  onSubmit: (replicas: number) => void
  onCancel: () => void
}) {
  const { locale } = useLocale()
  const copy = getK8sCopy(locale)

  return (
    <Sheet
      open={workload !== null}
      onClose={onCancel}
      title={copy.scaleTitle}
      size="md"
      data-testid="k8s-scale-sheet"
    >
      {workload ? (
        <ScaleSheetForm
          key={`${workload.kind}:${workload.namespace}/${workload.name}`}
          workload={workload}
          onSubmit={onSubmit}
          onCancel={onCancel}
        />
      ) : null}
    </Sheet>
  )
}
