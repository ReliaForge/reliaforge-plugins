import { Badge, Button } from "@reliaforge/plugin-sdk"
import { ChevronDown, ChevronRight, Plus } from "lucide-react"
import { useEffect, useMemo, useState } from "react"
import type { ObservabilityCopy } from "./i18n"
import type { LogQueryResponse, LogVolumeBucket, LokiLogEntry } from "./types"

export interface LogsFilterOverrides {
  namespace?: string
  app?: string
  pod?: string
  level?: string
  search?: string
  excludeNoise?: boolean
  start?: number | null
  end?: number | null
}

export interface LogsExplorerPanelProps {
  copy: ObservabilityCopy
  labelValues: Record<string, string[]>
  namespaceFilter: string
  appFilter: string
  podFilter: string
  levelFilter: string
  rangeFilter: string
  limitFilter: string
  searchFilter: string
  excludeNoise: boolean
  bucketStart: number | null
  bucketEnd: number | null
  logResult: LogQueryResponse | null
  loading: boolean
  error: string | null
  onNamespaceChange: (v: string) => void
  onAppChange: (v: string) => void
  onPodChange: (v: string) => void
  onLevelChange: (v: string) => void
  onRangeChange: (v: string) => void
  onLimitChange: (v: string) => void
  onSearchChange: (v: string) => void
  onExcludeNoiseChange: (v: boolean) => void
  onRunQuery: (overrides?: LogsFilterOverrides) => void
  onInspectTrace: (traceId: string) => void
}

type NormalizedLevel = "error" | "warn" | "info" | "debug"

const ANSI_ESCAPE_RE = new RegExp("\\x1b(?:[@-Z\\\\-_]|\\[[0-?]*[ -/]*[@-~])", "g")
const LOGFMT_PAIR_RE = /(?:^|\s)([A-Za-z_][A-Za-z0-9_.-]*)=("(?:\\.|[^"])*"|'(?:\\.|[^'])*'|[^\s]+)/g
const FILTERABLE_LABELS = new Set(["namespace", "app", "pod", "level", "detected_level"])
const MAX_PARSED_FIELDS = 24

function stripAnsi(line: string): string {
  return line.replace(ANSI_ESCAPE_RE, "")
}

function toEpochMs(ts: number): number {
  return ts > 1_000_000_000_000 ? ts : ts * 1000
}

function formatBucketHHmm(ts: number): string {
  const parsed = new Date(toEpochMs(ts))
  if (Number.isNaN(parsed.getTime())) return "--:--"
  const h = String(parsed.getHours()).padStart(2, "0")
  const m = String(parsed.getMinutes()).padStart(2, "0")
  return `${h}:${m}`
}

function formatEntryTimestamp(raw: string): string {
  if (!raw) return "—"
  const parsed = new Date(raw)
  if (Number.isNaN(parsed.getTime())) return raw
  const h = String(parsed.getHours()).padStart(2, "0")
  const m = String(parsed.getMinutes()).padStart(2, "0")
  const s = String(parsed.getSeconds()).padStart(2, "0")
  const ms = String(parsed.getMilliseconds()).padStart(3, "0")
  return `${h}:${m}:${s}.${ms}`
}

function normalizeLevel(raw: string | null | undefined): NormalizedLevel | null {
  if (!raw) return null
  const cleaned = raw.trim().toLowerCase()
  if (
    cleaned === "error"
    || cleaned === "err"
    || cleaned === "fatal"
    || cleaned === "critical"
    || cleaned === "crit"
    || cleaned === "panic"
    || cleaned === "emerg"
  ) {
    return "error"
  }
  if (cleaned === "warn" || cleaned === "warning") return "warn"
  if (cleaned === "info" || cleaned === "notice") return "info"
  if (cleaned === "debug" || cleaned === "trace") return "debug"
  return null
}

function levelBadgeSpec(
  level: NormalizedLevel | null,
  copy: ObservabilityCopy,
): { tone: "danger" | "warning" | "info" | "neutral"; label: string } | null {
  if (level === "error") return { tone: "danger", label: copy.logLevelError }
  if (level === "warn") return { tone: "warning", label: copy.logLevelWarn }
  if (level === "info") return { tone: "info", label: copy.logLevelInfo }
  if (level === "debug") return { tone: "neutral", label: copy.logLevelDebug }
  return null
}

function formatParsedJsonValue(val: unknown): string {
  if (val === null) return "null"
  if (val === undefined) return ""
  if (typeof val === "string") return val
  if (typeof val === "number" || typeof val === "boolean") return String(val)
  try {
    return JSON.stringify(val)
  } catch {
    return String(val)
  }
}

function unquoteLogfmtValue(raw: string): string {
  if (raw.length >= 2 && ((raw.startsWith('"') && raw.endsWith('"')) || (raw.startsWith("'") && raw.endsWith("'")))) {
    const inner = raw.slice(1, -1)
    return inner.replace(/\\(["'\\])/g, "$1")
  }
  return raw
}

function parseStructuredFields(cleanLine: string): Array<{ key: string; value: string; isJson: boolean }> {
  const trimmed = cleanLine.trim()
  if (trimmed.startsWith("{")) {
    try {
      const parsed = JSON.parse(trimmed) as unknown
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        const entries = Object.entries(parsed as Record<string, unknown>).slice(0, MAX_PARSED_FIELDS)
        return entries.map(([key, value]) => ({
          key,
          value: formatParsedJsonValue(value),
          isJson: true,
        }))
      }
    } catch {
      // Fall through to logfmt extraction when line is not valid JSON.
    }
  }

  const fields: Array<{ key: string; value: string; isJson: boolean }> = []
  const seen = new Set<string>()
  LOGFMT_PAIR_RE.lastIndex = 0
  let match = LOGFMT_PAIR_RE.exec(cleanLine)
  while (match && fields.length < MAX_PARSED_FIELDS) {
    const key = match[1]
    const value = unquoteLogfmtValue(match[2])
    if (!seen.has(key)) {
      seen.add(key)
      fields.push({ key, value, isJson: false })
    }
    match = LOGFMT_PAIR_RE.exec(cleanLine)
  }
  return fields
}

function getBucketQueryWindow(
  buckets: LogVolumeBucket[],
  index: number,
): { start: number; end: number } {
  const bucket = buckets[index]
  const start = bucket.timestamp
  const minStep = start > 1_000_000_000_000 ? 1000 : 1
  if (bucket.end_timestamp !== null && bucket.end_timestamp !== undefined && bucket.end_timestamp > start) {
    return { start, end: bucket.end_timestamp }
  }
  if (index + 1 < buckets.length) {
    const nextTs = buckets[index + 1].timestamp
    return { start, end: Math.max(start + minStep, nextTs) }
  }
  const prevStep =
    buckets.length > 1
      ? buckets[buckets.length - 1].timestamp - buckets[buckets.length - 2].timestamp
      : (start > 1_000_000_000_000 ? 60_000 : 60)
  return { start, end: start + Math.max(minStep, prevStep) }
}

function formatLevelSelectLabel(value: string, copy: ObservabilityCopy): string {
  if (value === "errors_warnings") return copy.logLevelErrorsWarnings
  if (value === "error") return copy.logLevelError
  if (value === "warn") return copy.logLevelWarn
  if (value === "info") return copy.logLevelInfo
  if (value === "debug") return copy.logLevelDebug
  return value
}

function selectOptionsWithCurrent(options: string[] | undefined, currentValue: string): string[] {
  const base = options ?? []
  if (currentValue && !base.includes(currentValue)) {
    return [currentValue, ...base]
  }
  return base
}

export function LogsExplorerPanel({
  copy,
  labelValues,
  namespaceFilter,
  appFilter,
  podFilter,
  levelFilter,
  rangeFilter,
  limitFilter,
  searchFilter,
  excludeNoise,
  bucketStart,
  bucketEnd,
  logResult,
  loading,
  error,
  onNamespaceChange,
  onAppChange,
  onPodChange,
  onLevelChange,
  onRangeChange,
  onLimitChange,
  onSearchChange,
  onExcludeNoiseChange,
  onRunQuery,
  onInspectTrace,
}: LogsExplorerPanelProps) {
  const [expandedRowKeys, setExpandedRowKeys] = useState<Record<string, boolean>>({})

  useEffect(() => {
    setExpandedRowKeys({})
  }, [logResult])

  const buckets = useMemo(() => logResult?.volume_buckets ?? [], [logResult])
  const allEntries = useMemo(() => logResult?.entries ?? [], [logResult])
  const hasBucketFilter = bucketStart !== null && bucketEnd !== null

  const volumeSummary = useMemo(() => {
    let total = 0
    let errors = 0
    let warns = 0
    let maxBucket = 1
    for (const bucket of buckets) {
      total += bucket.total
      errors += bucket.error
      warns += bucket.warn
      const bucketSum = Math.max(bucket.total, bucket.error + bucket.warn + bucket.info)
      if (bucketSum > maxBucket) maxBucket = bucketSum
    }
    return { total, errors, warns, maxBucket }
  }, [buckets])

  const displayedEntries = useMemo(() => {
    const indexed = allEntries.map((entry, idx) => ({
      entry,
      rowKey: `${entry.timestamp}-${idx}`,
    }))
    if (!hasBucketFilter) {
      return indexed
    }
    const startMs = toEpochMs(bucketStart)
    const endMs = toEpochMs(bucketEnd)
    return indexed.filter(({ entry }) => {
      const entryMs = Date.parse(entry.timestamp)
      if (Number.isNaN(entryMs)) return true
      return entryMs >= startMs && entryMs <= endMs
    })
  }, [allEntries, bucketEnd, bucketStart, hasBucketFilter])

  const filterSelects = [
    {
      label: copy.labelNamespace,
      value: namespaceFilter,
      onChange: onNamespaceChange,
      options: selectOptionsWithCurrent(labelValues.namespace, namespaceFilter),
      formatOption: (v: string) => v,
    },
    {
      label: copy.labelApp,
      value: appFilter,
      onChange: onAppChange,
      options: selectOptionsWithCurrent(labelValues.app, appFilter),
      formatOption: (v: string) => v,
    },
    {
      label: copy.labelPod,
      value: podFilter,
      onChange: onPodChange,
      options: selectOptionsWithCurrent(labelValues.pod, podFilter),
      formatOption: (v: string) => v,
    },
    {
      label: copy.labelLevel,
      value: levelFilter,
      onChange: onLevelChange,
      options: selectOptionsWithCurrent(
        ["errors_warnings", "error", "warn", "info", "debug"],
        levelFilter,
      ),
      formatOption: (v: string) => formatLevelSelectLabel(v, copy),
    },
  ]

  const applyLabelFilter = (labelKey: string, labelValue: string) => {
    if (labelKey === "namespace") {
      onNamespaceChange(labelValue)
      onRunQuery({ namespace: labelValue })
      return
    }
    if (labelKey === "app") {
      onAppChange(labelValue)
      onRunQuery({ app: labelValue })
      return
    }
    if (labelKey === "pod") {
      onPodChange(labelValue)
      onRunQuery({ pod: labelValue })
      return
    }
    if (labelKey === "level" || labelKey === "detected_level") {
      const normalized = normalizeLevel(labelValue) ?? labelValue
      onLevelChange(normalized)
      onRunQuery({ level: normalized })
    }
  }

  const applyFieldSearchFilter = (fieldKey: string, fieldValue: string, isJson: boolean) => {
    const nextSearch = fieldValue.trim()
      ? (isJson || /\s/.test(fieldValue) ? fieldValue : `${fieldKey}=${fieldValue}`)
      : `${fieldKey}=${fieldValue}`
    onSearchChange(nextSearch)
    onRunQuery({ search: nextSearch })
  }

  const toggleRow = (rowKey: string) => {
    setExpandedRowKeys((prev) => ({ ...prev, [rowKey]: !prev[rowKey] }))
  }

  const isErrorsWarnings = levelFilter === "errors_warnings"

  return (
    <div className="space-y-3">
      <div className="space-y-2 rounded-lg border border-line bg-panel p-2.5 shadow-panel">
        <div className="flex flex-wrap items-center gap-1.5" data-testid="logs-quick-pills">
          <button
            type="button"
            aria-pressed={isErrorsWarnings}
            data-testid="logs-pill-errors-warnings"
            onClick={() => {
              const next = isErrorsWarnings ? "" : "errors_warnings"
              onLevelChange(next)
              onRunQuery({ level: next })
            }}
            className={`inline-flex h-7 items-center gap-1.5 rounded-md border px-2.5 text-xs font-medium transition-colors ${
              isErrorsWarnings
                ? "border-danger/50 bg-danger-soft text-danger-ink"
                : "border-line bg-panel-inset text-muted hover:text-ink"
            }`}
          >
            {copy.logErrorsWarningsPill}
          </button>

          <button
            type="button"
            aria-pressed={excludeNoise}
            data-testid="logs-pill-exclude-noise"
            onClick={() => {
              const next = !excludeNoise
              onExcludeNoiseChange(next)
              onRunQuery({ excludeNoise: next })
            }}
            className={`inline-flex h-7 items-center gap-1.5 rounded-md border px-2.5 text-xs font-medium transition-colors ${
              excludeNoise
                ? "border-accent bg-accent-soft text-accent"
                : "border-line bg-panel-inset text-muted hover:text-ink"
            }`}
          >
            {copy.logExcludeNoisePill}
          </button>
        </div>

        <form
          className="flex flex-wrap items-center gap-2"
          onSubmit={(e) => {
            e.preventDefault()
            onRunQuery()
          }}
        >
          {filterSelects.map((item) => (
            <div
              key={item.label}
              className="inline-flex h-8 items-center gap-1.5 rounded-md border border-line bg-panel-inset px-2 text-xs"
            >
              <span className="shrink-0 text-[11px] text-muted">{item.label}</span>
              <select
                aria-label={item.label}
                value={item.value}
                onChange={(e) => item.onChange(e.target.value)}
                className="max-w-[9rem] bg-transparent text-xs text-ink focus:outline-none"
              >
                <option value="">{copy.allValues}</option>
                {item.options.map((v) => (
                  <option key={v} value={v}>
                    {item.formatOption(v)}
                  </option>
                ))}
              </select>
            </div>
          ))}

          <div className="inline-flex h-8 items-center gap-1.5 rounded-md border border-line bg-panel-inset px-2 text-xs">
            <span className="shrink-0 text-[11px] text-muted">{copy.labelRange}</span>
            <select
              aria-label={copy.labelRange}
              value={rangeFilter}
              onChange={(e) => onRangeChange(e.target.value)}
              className="bg-transparent text-xs tabular-nums text-ink focus:outline-none"
            >
              {["15m", "1h", "6h", "24h", "7d"].map((r) => (
                <option key={r} value={r}>
                  {r}
                </option>
              ))}
            </select>
          </div>

          <div className="inline-flex h-8 items-center gap-1.5 rounded-md border border-line bg-panel-inset px-2 text-xs">
            <span className="shrink-0 text-[11px] text-muted">{copy.labelLimit}</span>
            <select
              aria-label={copy.labelLimit}
              value={limitFilter}
              onChange={(e) => onLimitChange(e.target.value)}
              className="bg-transparent text-xs tabular-nums text-ink focus:outline-none"
            >
              {["100", "200", "500"].map((l) => (
                <option key={l} value={l}>
                  {l}
                </option>
              ))}
            </select>
          </div>

          <input
            type="text"
            aria-label={copy.labelSearch}
            value={searchFilter}
            onChange={(e) => onSearchChange(e.target.value)}
            placeholder={copy.searchPlaceholder}
            className="h-8 min-w-[10rem] flex-1 rounded-md border border-line bg-panel-inset px-2.5 text-xs text-ink placeholder:text-muted focus:border-accent focus:outline-none"
          />

          <Button type="submit" variant="primary" size="small" disabled={loading}>
            {copy.runQuery}
          </Button>
        </form>
      </div>

      {logResult?.query ? (
        <div
          data-testid="generated-logql"
          className="flex items-center gap-2 rounded-md border border-line bg-panel-inset px-3 py-1.5 text-xs"
        >
          <span className="shrink-0 font-medium text-muted">{copy.generatedLogql}</span>
          <code className="truncate font-mono text-ink" title={logResult.query}>
            {logResult.query}
          </code>
        </div>
      ) : null}

      {buckets.length > 0 ? (
        <section
          data-testid="log-volume-histogram"
          className="space-y-2 rounded-lg border border-line bg-panel p-3 shadow-panel"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <h3 className="font-semibold text-ink">{copy.logVolumeHeading}</h3>
              <Badge tone="neutral" className="tabular-nums">
                {copy.logVolumeTotal}: {volumeSummary.total}
              </Badge>
              <span className="tabular-nums font-medium text-danger-ink">
                {copy.logVolumeErrors}: {volumeSummary.errors}
              </span>
              <span className="tabular-nums font-medium text-warning-ink">
                {copy.logVolumeWarns}: {volumeSummary.warns}
              </span>
            </div>

            {hasBucketFilter ? (
              <Button
                type="button"
                variant="ghost"
                size="small"
                onClick={() => onRunQuery({ start: null, end: null })}
              >
                {copy.logVolumeClearBucket}
              </Button>
            ) : null}
          </div>

          <div className="h-24 flex items-end gap-0.5 sm:gap-1 pt-1">
            {buckets.map((bucket, idx) => {
              const { start, end } = getBucketQueryWindow(buckets, idx)
              const isSelected = hasBucketFilter && bucketStart === start
              const timeLabel = formatBucketHHmm(bucket.timestamp)
              const tooltip = `${timeLabel} · ${copy.logVolumeTotal}: ${bucket.total}, ${copy.logVolumeErrors}: ${bucket.error}, ${copy.logVolumeWarns}: ${bucket.warn}`
              const errorPct = (bucket.error / volumeSummary.maxBucket) * 100
              const warnPct = (bucket.warn / volumeSummary.maxBucket) * 100
              const infoPct = (bucket.info / volumeSummary.maxBucket) * 100
              const hasEntries = bucket.total > 0 || bucket.error + bucket.warn + bucket.info > 0

              return (
                <button
                  key={`${bucket.timestamp}-${idx}`}
                  type="button"
                  aria-pressed={isSelected}
                  aria-label={tooltip}
                  title={tooltip}
                  onClick={() => {
                    if (isSelected) {
                      onRunQuery({ start: null, end: null })
                    } else {
                      onRunQuery({ start, end })
                    }
                  }}
                  className={`flex h-full min-w-0 flex-1 flex-col justify-end rounded-sm px-[1px] transition-opacity focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent ${
                    hasBucketFilter && !isSelected
                      ? "opacity-40 hover:opacity-80"
                      : "hover:opacity-90"
                  } ${isSelected ? "bg-accent-soft/40 ring-1 ring-accent" : ""}`}
                >
                  {hasEntries ? (
                    <div className="flex h-full w-full flex-col justify-end overflow-hidden rounded-t-sm">
                      {bucket.error > 0 ? (
                        <div
                          className="w-full bg-danger"
                          style={{ height: `${errorPct}%`, minHeight: "2px" }}
                        />
                      ) : null}
                      {bucket.warn > 0 ? (
                        <div
                          className="w-full bg-warning"
                          style={{ height: `${warnPct}%`, minHeight: "2px" }}
                        />
                      ) : null}
                      {bucket.info > 0 ? (
                        <div
                          className="w-full bg-accent/70"
                          style={{ height: `${infoPct}%`, minHeight: "2px" }}
                        />
                      ) : null}
                    </div>
                  ) : (
                    <div className="h-px w-full bg-line/70" />
                  )}
                </button>
              )
            })}
          </div>

          <div className="flex items-center justify-between text-[10px] font-mono tabular-nums text-muted">
            <span>{formatBucketHHmm(buckets[0].timestamp)}</span>
            {buckets.length > 2 ? (
              <span>{formatBucketHHmm(buckets[Math.floor(buckets.length / 2)].timestamp)}</span>
            ) : null}
            <span>{formatBucketHHmm(buckets[buckets.length - 1].timestamp)}</span>
          </div>
        </section>
      ) : null}

      <section
        data-testid="log-viewer"
        className="overflow-hidden rounded-lg border border-line bg-panel shadow-panel"
      >
        <div className="flex items-center justify-between gap-2 border-b border-line bg-panel-inset px-3.5 py-2">
          <div className="flex items-center gap-2">
            <h3 className="text-xs font-semibold text-ink">{copy.logViewerTitle}</h3>
            <Badge tone="neutral" className="tabular-nums">
              {hasBucketFilter
                ? `${displayedEntries.length} / ${allEntries.length}`
                : String(displayedEntries.length)}
            </Badge>
          </div>
          {loading ? <span className="text-[11px] text-muted">{copy.loadingTitle}</span> : null}
        </div>

        {error ? (
          <div
            role="alert"
            className="m-3 rounded-md border border-danger/25 bg-danger-soft px-3 py-2 text-xs text-danger-ink"
          >
            {error}
          </div>
        ) : loading && allEntries.length === 0 ? (
          <div className="px-4 py-8 text-center text-xs text-muted">{copy.loadingTitle}</div>
        ) : displayedEntries.length === 0 ? (
          <div className="px-4 py-8 text-center text-xs text-muted">{copy.logsEmpty}</div>
        ) : (
          <div className="max-h-[680px] divide-y divide-line overflow-y-auto">
            {displayedEntries.map(({ entry, rowKey }: { entry: LokiLogEntry; rowKey: string }) => {
              const expanded = Boolean(expandedRowKeys[rowKey])
              const cleanLine = stripAnsi(entry.line)
              const resolvedLevel = normalizeLevel(
                entry.level || entry.labels?.level || entry.labels?.detected_level || entry.labels?.severity,
              )
              const badge = levelBadgeSpec(resolvedLevel, copy)
              const source = entry.labels?.pod || entry.labels?.app || entry.labels?.namespace
              const labelEntries = Object.entries(entry.labels ?? {})
              const parsedFields = expanded ? parseStructuredFields(cleanLine) : []

              return (
                <div key={rowKey} className="text-xs">
                  <div className="flex w-full items-start gap-2 px-3 py-2 transition-colors hover:bg-panel-inset/60">
                    <button
                      type="button"
                      aria-expanded={expanded}
                      onClick={() => toggleRow(rowKey)}
                      className="flex min-w-0 flex-1 items-start gap-2 rounded text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent"
                    >
                      <span className="mt-0.5 shrink-0 text-muted">
                        {expanded ? (
                          <ChevronDown className="h-3.5 w-3.5" aria-hidden="true" />
                        ) : (
                          <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" />
                        )}
                      </span>
                      <span className="shrink-0 font-mono text-[11px] tabular-nums text-muted">
                        {formatEntryTimestamp(entry.timestamp)}
                      </span>
                      {badge ? (
                        <Badge tone={badge.tone} className="shrink-0">
                          {badge.label}
                        </Badge>
                      ) : null}
                      {source ? (
                        <span
                          className="hidden max-w-[10rem] shrink-0 truncate font-mono text-[11px] text-muted sm:inline"
                          title={source}
                        >
                          {source}
                        </span>
                      ) : null}
                      <span className="min-w-0 flex-1 break-words font-mono text-xs text-ink">
                        {cleanLine}
                      </span>
                    </button>

                    {entry.trace_id ? (
                      <button
                        type="button"
                        data-testid="log-trace-pill"
                        title={copy.logViewTrace}
                        onClick={(e) => {
                          e.stopPropagation()
                          onInspectTrace(entry.trace_id!)
                        }}
                        className="shrink-0 rounded border border-accent/30 bg-accent-soft px-1.5 py-0.5 font-mono text-[11px] font-medium text-accent transition-colors hover:bg-accent/15 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent"
                      >
                        {`trace:${entry.trace_id.slice(0, 8)}`}
                      </button>
                    ) : null}
                  </div>

                  {expanded ? (
                    <div
                      data-testid="log-row-details"
                      className="space-y-3 border-t border-line/70 bg-panel-inset px-4 py-3"
                    >
                      {labelEntries.length > 0 ? (
                        <div className="space-y-1.5">
                          <div className="text-[11px] font-semibold text-muted">
                            {copy.logExpandLabels}
                          </div>
                          <div className="flex flex-wrap gap-1.5">
                            {labelEntries.map(([k, v]) => {
                              const filterable = FILTERABLE_LABELS.has(k) && v.trim().length > 0
                              return (
                                <span
                                  key={k}
                                  className="inline-flex max-w-full items-center gap-1.5 rounded border border-line bg-panel px-2 py-0.5 font-mono text-[11px] text-ink"
                                >
                                  <span className="text-muted">{k}=</span>
                                  <span className="truncate max-w-[16rem]" title={v}>{v}</span>
                                  {filterable ? (
                                    <button
                                      type="button"
                                      onClick={() => applyLabelFilter(k, v)}
                                      className="inline-flex items-center gap-0.5 rounded bg-accent-soft px-1 py-0.5 text-[10px] font-sans font-medium text-accent hover:bg-accent/20"
                                    >
                                      <Plus className="h-2.5 w-2.5" aria-hidden="true" />
                                      <span>{copy.logAddFilter}</span>
                                    </button>
                                  ) : null}
                                </span>
                              )
                            })}
                          </div>
                        </div>
                      ) : null}

                      {parsedFields.length > 0 ? (
                        <div className="space-y-1.5">
                          <div className="text-[11px] font-semibold text-muted">
                            {copy.logExpandFields}
                          </div>
                          <div className="flex flex-wrap gap-1.5">
                            {parsedFields.map((field) => (
                              <span
                                key={field.key}
                                className="inline-flex max-w-full items-center gap-1.5 rounded border border-line bg-panel px-2 py-0.5 font-mono text-[11px] text-ink"
                              >
                                <span className="text-muted">{field.key}=</span>
                                <span className="truncate max-w-[18rem]" title={field.value}>
                                  {field.value}
                                </span>
                                {field.value.length > 0 ? (
                                  <button
                                    type="button"
                                    onClick={() => applyFieldSearchFilter(field.key, field.value, field.isJson)}
                                    className="inline-flex items-center gap-0.5 rounded bg-accent-soft px-1 py-0.5 text-[10px] font-sans font-medium text-accent hover:bg-accent/20"
                                  >
                                    <Plus className="h-2.5 w-2.5" aria-hidden="true" />
                                    <span>{copy.logAddFilter}</span>
                                  </button>
                                ) : null}
                              </span>
                            ))}
                          </div>
                        </div>
                      ) : null}
                    </div>
                  ) : null}
                </div>
              )
            })}
          </div>
        )}
      </section>
    </div>
  )
}
