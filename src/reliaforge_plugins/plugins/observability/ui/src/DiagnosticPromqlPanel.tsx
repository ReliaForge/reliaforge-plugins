import {
  Badge,
  Button,
  Card,
  CardContent,
  CardHeader,
  Sparkline,
  type BadgeProps,
  type SdkLocale,
  type SparklineColor,
} from "@reliaforge/plugin-sdk"
import type { ObservabilityCopy } from "./i18n"
import type {
  DiagnosticMetricsResponse,
  DiagnosticQueryId,
  DiagnosticQueryOption,
  DiagnosticTimeRange,
} from "./types"

const DIAGNOSTIC_RANGES: readonly DiagnosticTimeRange[] = ["15m", "1h", "6h", "24h"]

function fallbackDiagnosticOptions(copy: ObservabilityCopy): DiagnosticQueryOption[] {
  return [
    {
      id: "cpu_throttling",
      label: copy.diagFallbackCpu,
      label_zh: copy.diagFallbackCpu,
      description: "",
      description_zh: "",
      unit: "%",
    },
    {
      id: "mem_working_set",
      label: copy.diagFallbackMem,
      label_zh: copy.diagFallbackMem,
      description: "",
      description_zh: "",
      unit: "MiB",
    },
    {
      id: "disk_io_latency",
      label: copy.diagFallbackDisk,
      label_zh: copy.diagFallbackDisk,
      description: "",
      description_zh: "",
      unit: "ms",
    },
    {
      id: "network_errors",
      label: copy.diagFallbackNet,
      label_zh: copy.diagFallbackNet,
      description: "",
      description_zh: "",
      unit: "/s",
    },
  ]
}

function diagnosticBadgeTone(tone: string): NonNullable<BadgeProps["tone"]> {
  if (tone === "healthy") return "success"
  if (tone === "warning") return "warning"
  if (tone === "danger") return "danger"
  return "neutral"
}

function diagnosticBadgeLabel(tone: string, copy: ObservabilityCopy): string {
  if (tone === "healthy") return copy.diagToneHealthy
  if (tone === "warning") return copy.diagToneWarning
  if (tone === "danger") return copy.diagToneDanger
  return copy.diagToneNeutral
}

function diagnosticSparklineColor(tone: string): SparklineColor {
  if (tone === "danger") return "danger"
  if (tone === "warning") return "warning"
  if (tone === "healthy") return "success"
  return "accent"
}

interface DiagnosticPromqlPanelProps {
  locale: SdkLocale
  copy: ObservabilityCopy
  selectedQuery: DiagnosticQueryId
  selectedRange: DiagnosticTimeRange
  data: DiagnosticMetricsResponse | null
  loading: boolean
  error: string | null
  onSelectQuery: (query: DiagnosticQueryId) => void
  onSelectRange: (range: DiagnosticTimeRange) => void
  onRetry: () => void
}

export function DiagnosticPromqlPanel({
  locale,
  copy,
  selectedQuery,
  selectedRange,
  data,
  loading,
  error,
  onSelectQuery,
  onSelectRange,
  onRetry,
}: DiagnosticPromqlPanelProps) {
  const options =
    data?.available_queries && data.available_queries.length > 0
      ? data.available_queries
      : fallbackDiagnosticOptions(copy)

  const selected = data?.selected ?? null
  const activeOption = options.find((opt) => opt.id === selectedQuery) ?? options[0]
  const activeDesc = locale === "zh" ? activeOption?.description_zh : activeOption?.description
  const seriesValues = selected?.series.map((p) => p.value) ?? []
  const minVal = seriesValues.length > 0 ? Math.min(...seriesValues).toFixed(2) : null
  const maxVal = seriesValues.length > 0 ? Math.max(...seriesValues).toFixed(2) : null

  return (
    <Card data-testid="metrics-diagnostics-panel" className="border-line bg-panel shadow-panel">
      <CardHeader className="flex flex-col gap-3 border-b border-line px-4 py-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h2 className="text-sm font-semibold text-ink">{copy.diagHeading}</h2>
          <p className="text-xs text-muted">{copy.diagSubtitle}</p>
        </div>

        <div className="flex flex-wrap items-center gap-1" role="group" aria-label={copy.labelRange}>
          {DIAGNOSTIC_RANGES.map((rangeOpt) => {
            const active = selectedRange === rangeOpt
            return (
              <button
                key={rangeOpt}
                type="button"
                aria-pressed={active}
                onClick={() => onSelectRange(rangeOpt)}
                className={`h-7 rounded-md border px-2.5 text-xs font-medium tabular-nums transition-colors ${
                  active
                    ? "border-accent bg-accent-soft text-accent"
                    : "border-line bg-panel-inset text-muted hover:text-ink"
                }`}
              >
                {rangeOpt}
              </button>
            )
          })}
        </div>
      </CardHeader>

      <CardContent className="space-y-3.5 p-4">
        <div className="flex flex-wrap gap-1.5" role="group" aria-label={copy.diagHeading}>
          {options.map((opt) => {
            const active = selectedQuery === opt.id
            const label = locale === "zh" ? opt.label_zh : opt.label
            return (
              <button
                key={opt.id}
                type="button"
                aria-pressed={active}
                data-testid={`diag-query-${opt.id}`}
                onClick={() => onSelectQuery(opt.id)}
                className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-xs font-medium transition-colors ${
                  active
                    ? "border-accent bg-accent-soft text-ink"
                    : "border-line bg-panel-inset text-muted hover:text-ink"
                }`}
              >
                <span>{label}</span>
                <span className="text-[11px] opacity-75">{opt.unit}</span>
              </button>
            )
          })}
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
        ) : loading && !selected ? (
          <p className="text-xs text-muted">{copy.diagLoading}</p>
        ) : selected ? (
          <div className="space-y-3">
            <div className="flex flex-col gap-3 rounded-md border border-line bg-panel-inset p-3.5 sm:flex-row sm:items-center sm:justify-between">
              <div className="space-y-1">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-xs font-medium text-muted">
                    {locale === "zh" ? selected.label_zh : selected.label}
                  </span>
                  <Badge tone={diagnosticBadgeTone(selected.tone)} data-testid="diagnostic-tone-badge">
                    {diagnosticBadgeLabel(selected.tone, copy)}
                  </Badge>
                </div>
                <div className="flex items-baseline gap-2">
                  <span className="text-2xl font-semibold tabular-nums text-ink" data-testid="diagnostic-current-value">
                    {selected.current_value}
                  </span>
                  {minVal !== null && maxVal !== null ? (
                    <span className="text-xs tabular-nums text-muted">
                      {copy.seriesMin} {minVal} · {copy.seriesMax} {maxVal}
                    </span>
                  ) : null}
                </div>
                {activeDesc ? <p className="text-xs text-muted">{activeDesc}</p> : null}
              </div>

              <div className="shrink-0">
                {seriesValues.length > 0 ? (
                  <Sparkline
                    values={seriesValues}
                    color={diagnosticSparklineColor(selected.tone)}
                    label={locale === "zh" ? selected.label_zh : selected.label}
                    width={240}
                    height={48}
                  />
                ) : (
                  <span className="text-xs text-muted">{copy.diagNoSeries}</span>
                )}
              </div>
            </div>

            <div
              data-testid="diagnostic-promql-preview"
              className="flex items-start gap-2 rounded-md border border-line bg-panel-inset px-3 py-2 text-xs"
            >
              <span className="shrink-0 font-medium text-muted">{copy.diagPromqlLabel}</span>
              <code className="break-all font-mono text-ink">{selected.promql_preview}</code>
            </div>
          </div>
        ) : null}
      </CardContent>
    </Card>
  )
}
