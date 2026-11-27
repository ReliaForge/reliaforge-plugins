import {
  Badge,
  Button,
  Card,
  CardContent,
  CardHeader,
  LogViewer,
  TerminalPane,
  apiFetch,
  createWebSocketUrl,
  useLocale,
  type LogLine,
} from "@reliaforge/plugin-sdk"
import { X } from "lucide-react"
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

export function PodLogsPanel({ pod, onClose }: { pod: K8sPod; onClose: () => void }) {
  const { locale } = useLocale()
  const copy = getK8sCopy(locale)

  const [container, setContainer] = useState(pod.containers[0] ?? "")
  const [previous, setPrevious] = useState(false)
  const [tailLines, setTailLines] = useState(200)
  const [streaming, setStreaming] = useState(true)
  const [snapshotLines, setSnapshotLines] = useState<LogLine[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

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
    if (!streaming) {
      void loadSnapshot()
    }
  }, [loadSnapshot, streaming])

  const streamUrl = streaming
    ? `/plugins/kubernetes/pods/${encodeURIComponent(pod.namespace)}/${encodeURIComponent(pod.name)}/logs/stream?${queryParams}`
    : undefined

  return (
    <Card data-testid="k8s-pod-logs-panel">
      <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-3 space-y-0">
        <div>
          <h3 className="text-sm font-semibold text-ink">
            {copy.logsTitle}: {pod.namespace}/{pod.name}
          </h3>
        </div>
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <label className="inline-flex items-center gap-1.5">
            <span className="text-muted">{copy.containerLabel}</span>
            <select
              aria-label={copy.containerLabel}
              value={container}
              onChange={(e) => setContainer(e.target.value)}
              className="rounded border border-line bg-canvas px-2 py-1 text-xs text-ink"
            >
              {pod.containers.map((c) => (
                <option key={c} value={c}>
                  {c}
                </option>
              ))}
            </select>
          </label>
          <label className="inline-flex items-center gap-1.5">
            <span className="text-muted">{copy.tailLinesLabel}</span>
            <select
              aria-label={copy.tailLinesLabel}
              value={tailLines}
              onChange={(e) => setTailLines(Number(e.target.value))}
              className="rounded border border-line bg-canvas px-2 py-1 text-xs tabular-nums text-ink"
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
            {copy.previousToggle}
          </label>
          <label className="inline-flex items-center gap-1.5 text-muted">
            <input
              type="checkbox"
              checked={streaming}
              onChange={(e) => setStreaming(e.target.checked)}
            />
            {copy.liveStreamToggle}
          </label>
          <Button type="button" variant="ghost" size="small" onClick={onClose}>
            <X className="h-4 w-4" aria-hidden="true" />
            {copy.close}
          </Button>
        </div>
      </CardHeader>
      <CardContent>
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
      </CardContent>
    </Card>
  )
}

const EXEC_SHELLS = ["/bin/sh", "/bin/bash", "/bin/ash"] as const

export function PodExecPanel({ pod, onClose }: { pod: K8sPod; onClose: () => void }) {
  const { locale } = useLocale()
  const copy = getK8sCopy(locale)

  const [container, setContainer] = useState(pod.containers[0] ?? "")
  const [shell, setShell] = useState<string>("/bin/sh")

  const connection = useMemo(() => {
    const params = new URLSearchParams()
    if (container) params.set("container", container)
    params.set("shell", shell)
    return {
      wsUrl: createWebSocketUrl(
        `/plugins/kubernetes/ws/pods/${encodeURIComponent(pod.namespace)}/${encodeURIComponent(pod.name)}/exec?${params.toString()}`,
      ),
    }
  }, [container, pod.name, pod.namespace, shell])

  return (
    <Card data-testid="k8s-pod-exec-panel">
      <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-3 space-y-0">
        <h3 className="text-sm font-semibold text-ink">
          {copy.execTitle}: {pod.namespace}/{pod.name}
        </h3>
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <label className="inline-flex items-center gap-1.5">
            <span className="text-muted">{copy.containerLabel}</span>
            <select
              aria-label={copy.containerLabel}
              value={container}
              onChange={(e) => setContainer(e.target.value)}
              className="rounded border border-line bg-canvas px-2 py-1 text-xs text-ink"
            >
              {pod.containers.map((c) => (
                <option key={c} value={c}>
                  {c}
                </option>
              ))}
            </select>
          </label>
          <label className="inline-flex items-center gap-1.5">
            <span className="text-muted">{copy.shellLabel}</span>
            <select
              aria-label={copy.shellLabel}
              value={shell}
              onChange={(e) => setShell(e.target.value)}
              className="rounded border border-line bg-canvas px-2 py-1 font-mono text-xs text-ink"
            >
              {EXEC_SHELLS.map((sh) => (
                <option key={sh} value={sh}>
                  {sh}
                </option>
              ))}
            </select>
          </label>
          <Button type="button" variant="ghost" size="small" onClick={onClose}>
            <X className="h-4 w-4" aria-hidden="true" />
            {copy.close}
          </Button>
        </div>
      </CardHeader>
      <CardContent>
        <TerminalPane title={`${pod.namespace}/${pod.name} (${shell})`} connection={connection} />
      </CardContent>
    </Card>
  )
}

export function ManifestDrawer({
  manifest,
  loading,
  error,
  onClose,
}: {
  manifest: K8sManifestResponse | null
  loading: boolean
  error: string | null
  onClose: () => void
}) {
  const { locale } = useLocale()
  const copy = getK8sCopy(locale)

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose()
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [onClose])

  return (
    <div
      className="fixed inset-0 z-40 flex justify-end bg-inverse/55"
      role="presentation"
      onClick={onClose}
    >
      <aside
        role="dialog"
        aria-modal="true"
        aria-label={copy.manifestTitle}
        data-testid="k8s-manifest-drawer"
        className="flex h-full w-full max-w-3xl flex-col overflow-hidden border-l border-line bg-panel text-ink shadow-lift"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between gap-3 border-b border-line bg-canvas/60 px-5 py-4">
          <div>
            <p className="text-[11px] font-semibold uppercase tracking-[0.16em] text-accent">
              {copy.manifestTitle}
            </p>
            {manifest ? (
              <h2 className="mt-0.5 font-mono text-sm font-semibold text-ink">
                {manifest.kind} {manifest.namespace}/{manifest.name}
              </h2>
            ) : null}
          </div>
          <Button type="button" variant="ghost" size="small" autoFocus onClick={onClose}>
            <X className="h-4 w-4" aria-hidden="true" />
            {copy.close}
          </Button>
        </div>
        <div className="flex-1 space-y-3 overflow-y-auto p-5">
          {loading ? <p className="text-xs text-muted">{copy.loadingTitle}</p> : null}
          {error ? (
            <p role="alert" className="rounded-md bg-danger-soft px-3 py-2 text-xs text-danger-ink">
              {error}
            </p>
          ) : null}
          {manifest && manifest.redacted_fields.length > 0 ? (
            <div className="rounded-md border border-warning-ink/20 bg-warning-soft px-3 py-2 text-xs text-warning-ink">
              <span className="font-semibold">{copy.redactedNotice}: </span>
              <span className="font-mono">{manifest.redacted_fields.join(", ")}</span>
            </div>
          ) : null}
          {manifest ? (
            <pre className="overflow-auto rounded-md border border-line bg-inverse p-4 font-mono text-xs leading-5 text-code-ink tabular-nums">
              {JSON.stringify(manifest.manifest, null, 2)}
            </pre>
          ) : null}
        </div>
      </aside>
    </div>
  )
}

export function ScalePromptModal({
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

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") onCancel()
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [onCancel])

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
    <div
      className="fixed inset-0 z-40 grid place-items-center bg-inverse/55 p-4"
      role="presentation"
      onClick={onCancel}
    >
      <form
        role="dialog"
        aria-modal="true"
        aria-label={copy.scaleTitle}
        onSubmit={handleSubmit}
        className="w-full max-w-sm rounded-lg border border-line bg-panel p-5 text-ink shadow-lift"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between gap-2">
          <h3 className="text-sm font-semibold text-ink">{copy.scaleTitle}</h3>
          <Badge tone="neutral">{workload.kind}</Badge>
        </div>
        <p className="mt-1 font-mono text-xs text-muted">
          {workload.namespace}/{workload.name}
        </p>
        <label className="mt-4 block space-y-1.5 text-xs">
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
            className="w-full rounded-md border border-line bg-canvas px-3 py-2 font-mono text-sm tabular-nums text-ink"
          />
        </label>
        {validationError ? (
          <p role="alert" className="mt-3 rounded-md bg-danger-soft px-3 py-2 text-xs text-danger-ink">
            {validationError}
          </p>
        ) : null}
        <div className="mt-5 flex justify-end gap-2">
          <Button type="button" variant="secondary" size="small" onClick={onCancel}>
            {copy.cancelBtn}
          </Button>
          <Button type="submit" variant="primary" size="small">
            {copy.scaleContinue}
          </Button>
        </div>
      </form>
    </div>
  )
}
