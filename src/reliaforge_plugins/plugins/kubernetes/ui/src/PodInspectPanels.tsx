import {
  Badge,
  Button,
  LogViewer,
  Sheet,
  Status,
  TerminalPane,
  apiFetch,
  createWebSocketUrl,
  useLocale,
  type LogLine,
} from "@reliaforge/plugin-sdk"
import { Check, Copy, ScrollText, Terminal } from "lucide-react"
import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react"
import { getK8sCopy } from "./i18n"
import type { K8sManifestResponse, K8sPod, K8sPodLogsResponse, K8sWorkload } from "./types"

function parseK8sLogSse(event: MessageEvent<string>): LogLine | null {
  if (!event.data) return null
  try {
    const parsed = JSON.parse(event.data) as { line?: unknown; message?: unknown; timestamp?: unknown }
    const text = typeof parsed.line === "string"
      ? parsed.line
      : typeof parsed.message === "string"
        ? parsed.message
        : event.data
    return {
      timestamp: typeof parsed.timestamp === "string" ? parsed.timestamp : undefined,
      message: text,
    }
  } catch {
    return { message: event.data }
  }
}

const EXEC_SHELLS = ["/bin/sh", "/bin/bash", "/bin/ash"] as const

function PodInspectSheetInner({
  pod,
  tab,
  onTabChange,
}: {
  pod: K8sPod
  tab: "logs" | "exec"
  onTabChange: (tab: "logs" | "exec") => void
}) {
  const { locale } = useLocale()
  const copy = getK8sCopy(locale)

  const [container, setContainer] = useState(pod.containers[0] ?? "")
  const [previous, setPrevious] = useState(false)
  const [tailLines, setTailLines] = useState(200)
  const [streaming, setStreaming] = useState(true)
  const [snapshotLines, setSnapshotLines] = useState<LogLine[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [shell, setShell] = useState<string>("/bin/sh")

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
        `/plugins/kubernetes/pods/${encodeURIComponent(pod.namespace)}/${encodeURIComponent(pod.name)}/logs?${queryParams}`,
      )
      setSnapshotLines(data.lines.map((line, idx) => ({ id: `${idx}`, message: line })))
    } catch (err) {
      setError(err instanceof Error ? err.message : copy.errorFallback)
    } finally {
      setLoading(false)
    }
  }, [copy.errorFallback, pod.name, pod.namespace, queryParams])

  useEffect(() => {
    if (tab === "logs" && !streaming) {
      void loadSnapshot()
    }
  }, [loadSnapshot, streaming, tab])

  const streamUrl = tab === "logs" && streaming
    ? `/plugins/kubernetes/pods/${encodeURIComponent(pod.namespace)}/${encodeURIComponent(pod.name)}/logs/stream?${queryParams}`
    : undefined

  const connection = useMemo(() => {
    if (tab !== "exec" || !pod.exec_allowed) return null
    const params = new URLSearchParams()
    if (container) params.set("container", container)
    params.set("shell", shell)
    return {
      wsUrl: createWebSocketUrl(
        `/plugins/kubernetes/ws/pods/${encodeURIComponent(pod.namespace)}/${encodeURIComponent(pod.name)}/exec?${params.toString()}`,
      ),
    }
  }, [container, pod.exec_allowed, pod.name, pod.namespace, shell, tab])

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
  onTabChange,
  onClose,
}: {
  pod: K8sPod | null
  tab: "logs" | "exec"
  onTabChange: (tab: "logs" | "exec") => void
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
          key={`${pod.namespace}/${pod.name}`}
          pod={pod}
          tab={tab === "exec" && !pod.exec_allowed ? "logs" : tab}
          onTabChange={onTabChange}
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
  const [copied, setCopied] = useState(false)

  const jsonText = useMemo(
    () => (manifest ? JSON.stringify(manifest.manifest, null, 2) : ""),
    [manifest],
  )

  const realRedacted = useMemo(
    () => (manifest?.redacted_fields ?? []).filter((field) => field !== "metadata.managedFields"),
    [manifest?.redacted_fields],
  )

  const handleCopy = async () => {
    if (!jsonText || !navigator?.clipboard?.writeText) return
    try {
      await navigator.clipboard.writeText(jsonText)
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
            <Button type="button" variant="secondary" size="small" onClick={() => void handleCopy()}>
              {copied ? <Check className="h-3.5 w-3.5 text-accent" aria-hidden="true" /> : <Copy className="h-3.5 w-3.5" aria-hidden="true" />}
              <span>{copied ? copy.copiedJson : copy.copyJson}</span>
            </Button>
          </div>
        ) : null
      }
    >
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
            {jsonText}
          </pre>
        ) : null}
      </div>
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
