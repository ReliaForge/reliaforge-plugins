import {
  Badge,
  Button,
  DataTable,
  PageHeader,
  PluginLink,
  RelativeTime,
  Sheet,
  Sparkline,
  StatGrid,
  StatTile,
  StatePanel,
  Status,
  apiFetch,
  useLocale,
  type DataTableColumn,
  type PluginPageProps,
  type SdkLocale,
  type SparklineColor,
  type StatusTone,
} from "@reliaforge/plugin-sdk"
import {
  Activity,
  ArrowRight,
  ChevronRight,
  ExternalLink,
  Globe,
  Network,
  Play,
  RefreshCw,
  ShieldCheck,
} from "lucide-react"
import { useCallback, useEffect, useMemo, useState } from "react"
import {
  formatCertIssuer,
  formatCertSubject,
  formatProbeCompletedNotice,
  formatSampleCount,
  getEdgeHealthCopy,
  localizeDnsDetail,
  localizeProbeDetail,
  localizeResolver,
  localizeTlsDetail,
} from "./i18n"
import type {
  DnsCheckResult,
  EdgeHealthSnapshotResponse,
  EndpointProbeResult,
  TlsCertResult,
} from "./types"

type EdgeTab = "endpoints" | "tls" | "dns"
type EdgeCopy = ReturnType<typeof getEdgeHealthCopy>

function isHttpUrl(target: string): boolean {
  return /^https?:\/\//i.test(target.trim())
}

function endpointStatusSpec(
  status: EndpointProbeResult["status"],
  copy: EdgeCopy,
): { tone: StatusTone; label: string; sparkColor: SparklineColor } {
  if (status === "healthy") {
    return { tone: "success", label: copy.statusHealthy, sparkColor: "success" }
  }
  if (status === "degraded") {
    return { tone: "warning", label: copy.statusDegraded, sparkColor: "warning" }
  }
  if (status === "down") {
    return { tone: "danger", label: copy.statusDown, sparkColor: "danger" }
  }
  return { tone: "neutral", label: copy.statusUnknown, sparkColor: "muted" }
}

function tlsStatusSpec(
  status: TlsCertResult["status"],
  copy: EdgeCopy,
): { tone: StatusTone; label: string } {
  if (status === "healthy") return { tone: "success", label: copy.statusHealthy }
  if (status === "expiring_soon") return { tone: "warning", label: copy.statusExpiringSoon }
  if (status === "expired") return { tone: "danger", label: copy.statusExpired }
  return { tone: "danger", label: copy.statusError }
}

function dnsStatusSpec(
  status: DnsCheckResult["status"],
  copy: EdgeCopy,
): { tone: StatusTone; label: string } {
  if (status === "healthy") return { tone: "success", label: copy.statusHealthy }
  if (status === "mismatch") return { tone: "danger", label: copy.statusMismatch }
  return { tone: "danger", label: copy.statusError }
}

function formatUtcDate(iso: string | null): string {
  if (!iso) return "—"
  const parsed = new Date(iso)
  if (Number.isNaN(parsed.getTime())) return iso
  return `${parsed.toISOString().slice(0, 16).replace("T", " ")} UTC`
}

function LatencyTrendCell({
  endpoint,
  color,
  locale,
  copy,
}: {
  endpoint: EndpointProbeResult
  color: SparklineColor
  locale: SdkLocale
  copy: EdgeCopy
}) {
  const count = endpoint.latency_history_ms.length
  if (count === 0) {
    return <span className="text-xs text-muted">—</span>
  }
  if (count < 3) {
    const latest = endpoint.latency_history_ms[count - 1]
    return (
      <span
        data-testid={`sparkline-pending-${endpoint.id}`}
        className="inline-flex items-center gap-1 whitespace-nowrap rounded border border-line/60 bg-panel-inset px-1.5 py-0.5 text-[11px] text-muted tabular-nums"
      >
        <span>{formatSampleCount(count, locale)}</span>
        <span className="font-mono text-ink/80">{latest.toFixed(1)} ms</span>
      </span>
    )
  }
  return (
    <Sparkline
      values={endpoint.latency_history_ms}
      min={0}
      color={color}
      height={20}
      width={72}
      label={`${endpoint.name} ${copy.colLatency}`}
    />
  )
}

function ExternalTargetValue({ target }: { target: string }) {
  if (!isHttpUrl(target)) {
    return <span className="font-mono text-xs text-muted">{target}</span>
  }
  return (
    <a
      href={target}
      target="_blank"
      rel="noreferrer"
      onClick={(e) => e.stopPropagation()}
      title={target}
      className="inline-flex max-w-full items-center gap-1 font-mono text-xs text-accent hover:underline"
    >
      <span className="truncate">{target}</span>
      <ExternalLink className="h-3 w-3 shrink-0" aria-hidden="true" />
    </a>
  )
}

function TriagePluginPill({
  pluginId,
  label,
  testId,
}: {
  pluginId: string
  label: string
  testId?: string
}) {
  return (
    <PluginLink
      pluginId={pluginId}
      to=""
      data-testid={testId}
      className="inline-flex items-center gap-1 rounded-md border border-line bg-panel px-2.5 py-1 text-xs font-medium text-accent transition-colors hover:border-accent/40 hover:bg-panel-inset"
    >
      <span>{label}</span>
      <ArrowRight className="h-3 w-3 shrink-0" aria-hidden="true" />
    </PluginLink>
  )
}

function EndpointDetailSheet({
  endpoint,
  onClose,
  locale,
  copy,
}: {
  endpoint: EndpointProbeResult | null
  onClose: () => void
  locale: SdkLocale
  copy: EdgeCopy
}) {
  const spec = endpoint ? endpointStatusSpec(endpoint.status, copy) : null
  return (
    <Sheet
      open={endpoint !== null}
      onClose={onClose}
      title={endpoint ? endpoint.name : ""}
      meta={
        endpoint && spec ? (
          <div data-rf-plugin="edge_health" className="flex flex-wrap items-center gap-2">
            <Status value={endpoint.status} tone={spec.tone} label={spec.label} />
            <Badge tone="neutral">{endpoint.kind.toUpperCase()}</Badge>
            {endpoint.status_code !== null ? (
              <Badge tone="neutral" className="font-mono tabular-nums">
                HTTP {endpoint.status_code}
              </Badge>
            ) : null}
          </div>
        ) : null
      }
      actions={
        endpoint ? (
          <TriagePluginPill
            pluginId="endpoint_triage"
            label={copy.openEndpointTriage}
            testId="edge-endpoint-sheet-triage"
          />
        ) : null
      }
      size="lg"
      data-testid="edge-endpoint-sheet"
    >
      {endpoint && spec ? (
        <div data-rf-plugin="edge_health" className="space-y-4">
          <dl className="grid grid-cols-1 gap-3 rounded-lg border border-line bg-panel-inset p-3.5 text-xs sm:grid-cols-2">
            <div className="sm:col-span-2">
              <dt className="text-muted">{copy.sheetTarget}</dt>
              <dd className="mt-1 break-all">
                <ExternalTargetValue target={endpoint.target} />
              </dd>
            </div>
            <div>
              <dt className="text-muted">{copy.sheetKind}</dt>
              <dd className="mt-1 font-mono text-ink">{endpoint.kind.toUpperCase()}</dd>
            </div>
            <div>
              <dt className="text-muted">{copy.sheetStatusCode}</dt>
              <dd className="mt-1 font-mono text-ink tabular-nums">
                {endpoint.status_code !== null ? endpoint.status_code : "—"}
              </dd>
            </div>
            <div>
              <dt className="text-muted">{copy.sheetLatency}</dt>
              <dd className="mt-1 font-mono text-ink tabular-nums">
                {endpoint.latency_ms !== null ? `${endpoint.latency_ms.toFixed(1)} ms` : "—"}
              </dd>
            </div>
            <div>
              <dt className="text-muted">{copy.sheetCheckedAt}</dt>
              <dd className="mt-1 flex flex-wrap items-center gap-1.5 font-mono text-ink tabular-nums">
                <span>{formatUtcDate(endpoint.checked_at)}</span>
                <RelativeTime value={endpoint.checked_at} className="text-muted" />
              </dd>
            </div>
            <div className="sm:col-span-2">
              <dt className="text-muted">{copy.sheetDetail}</dt>
              <dd className="mt-1 text-ink">
                {localizeProbeDetail(endpoint.detail, locale) || "—"}
              </dd>
            </div>
          </dl>

          <div className="space-y-2">
            <h3 className="text-xs font-semibold text-muted">{copy.sheetTrendTitle}</h3>
            {endpoint.latency_history_ms.length === 0 ? (
              <p className="rounded-lg border border-line bg-panel px-3 py-2 text-xs text-muted">
                {copy.sheetNoTrend}
              </p>
            ) : (
              <div className="flex flex-wrap items-center gap-3 rounded-lg border border-line bg-panel px-3 py-2.5">
                {endpoint.latency_history_ms.length >= 3 ? (
                  <Sparkline
                    values={endpoint.latency_history_ms}
                    min={0}
                    color={spec.sparkColor}
                    height={28}
                    width={180}
                    label={`${endpoint.name} ${copy.colLatency}`}
                  />
                ) : (
                  <Badge tone="neutral" className="tabular-nums">
                    {formatSampleCount(endpoint.latency_history_ms.length, locale)}
                  </Badge>
                )}
                <div className="flex flex-wrap gap-1.5">
                  {endpoint.latency_history_ms.map((sample, idx) => (
                    <span
                      key={`${idx}-${sample}`}
                      className="rounded border border-line bg-panel-inset px-1.5 py-0.5 font-mono text-[11px] text-ink tabular-nums"
                    >
                      {sample.toFixed(1)} ms
                    </span>
                  ))}
                </div>
              </div>
            )}
          </div>
        </div>
      ) : null}
    </Sheet>
  )
}

function TlsDetailSheet({
  cert,
  onClose,
  locale,
  copy,
}: {
  cert: TlsCertResult | null
  onClose: () => void
  locale: SdkLocale
  copy: EdgeCopy
}) {
  return (
    <Sheet
      open={cert !== null}
      onClose={onClose}
      title={cert ? cert.host : ""}
      meta={
        cert ? (
          <div data-rf-plugin="edge_health" className="flex flex-wrap items-center gap-2">
            <Status
              value={cert.status}
              tone={tlsStatusSpec(cert.status, copy).tone}
              label={tlsStatusSpec(cert.status, copy).label}
            />
            <Badge tone="neutral" className="font-mono tabular-nums">
              :{cert.port}
            </Badge>
            {cert.days_remaining !== null ? (
              <Badge tone={tlsStatusSpec(cert.status, copy).tone} className="tabular-nums">
                {cert.days_remaining}
                {copy.daysUnit}
              </Badge>
            ) : null}
          </div>
        ) : null
      }
      actions={
        cert ? (
          <TriagePluginPill
            pluginId="endpoint_triage"
            label={copy.openEndpointTriage}
            testId="edge-tls-sheet-triage"
          />
        ) : null
      }
      size="lg"
      data-testid="edge-tls-sheet"
    >
      {cert ? (
        <div data-rf-plugin="edge_health" className="space-y-4">
          <dl className="grid grid-cols-1 gap-3 rounded-lg border border-line bg-panel-inset p-3.5 text-xs sm:grid-cols-2">
            <div>
              <dt className="text-muted">{copy.sheetIssuer}</dt>
              <dd className="mt-1 break-all font-mono text-ink">
                {formatCertIssuer(cert.issuer) || "—"}
              </dd>
            </div>
            <div>
              <dt className="text-muted">{copy.sheetSubject}</dt>
              <dd className="mt-1 break-all font-mono text-ink">
                {formatCertSubject(cert.subject) || "—"}
              </dd>
            </div>
            <div>
              <dt className="text-muted">{copy.sheetExpiresAt}</dt>
              <dd className="mt-1 flex flex-wrap items-center gap-1.5 font-mono text-ink tabular-nums">
                <span>{formatUtcDate(cert.not_after)}</span>
                <RelativeTime value={cert.not_after} className="text-muted" />
              </dd>
            </div>
            <div>
              <dt className="text-muted">{copy.sheetCheckedAt}</dt>
              <dd className="mt-1 flex flex-wrap items-center gap-1.5 font-mono text-ink tabular-nums">
                <span>{formatUtcDate(cert.checked_at)}</span>
                <RelativeTime value={cert.checked_at} className="text-muted" />
              </dd>
            </div>
            <div className="sm:col-span-2">
              <dt className="text-muted">{copy.sheetDetail}</dt>
              <dd className="mt-1 text-ink">{localizeTlsDetail(cert.detail, locale) || "—"}</dd>
            </div>
          </dl>

          <div className="space-y-2">
            <h3 className="text-xs font-semibold text-muted">{copy.sheetSansTitle}</h3>
            {cert.sans.length === 0 ? (
              <p className="rounded-lg border border-line bg-panel px-3 py-2 text-xs text-muted">
                {copy.sheetNoSans}
              </p>
            ) : (
              <ul className="flex flex-wrap gap-1.5">
                {cert.sans.map((san) => (
                  <li
                    key={san}
                    className="rounded border border-line bg-panel-inset px-2 py-0.5 font-mono text-xs text-ink"
                  >
                    {san}
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      ) : null}
    </Sheet>
  )
}

function DnsDetailSheet({
  dnsCheck,
  onClose,
  locale,
  copy,
}: {
  dnsCheck: DnsCheckResult | null
  onClose: () => void
  locale: SdkLocale
  copy: EdgeCopy
}) {
  const spec = dnsCheck ? dnsStatusSpec(dnsCheck.status, copy) : null
  return (
    <Sheet
      open={dnsCheck !== null}
      onClose={onClose}
      title={dnsCheck ? dnsCheck.hostname : ""}
      meta={
        dnsCheck && spec ? (
          <div data-rf-plugin="edge_health" className="flex flex-wrap items-center gap-2">
            <Status value={dnsCheck.status} tone={spec.tone} label={spec.label} />
            <Badge tone="neutral">{dnsCheck.record_type}</Badge>
            {dnsCheck.latency_ms !== null ? (
              <Badge tone="neutral" className="font-mono tabular-nums">
                {dnsCheck.latency_ms.toFixed(1)} ms
              </Badge>
            ) : null}
          </div>
        ) : null
      }
      actions={
        dnsCheck ? (
          <TriagePluginPill
            pluginId="dns_cache_ops"
            label={copy.openDnsDiagnostics}
            testId="edge-dns-sheet-triage"
          />
        ) : null
      }
      size="lg"
      data-testid="edge-dns-sheet"
    >
      {dnsCheck ? (
        <div data-rf-plugin="edge_health" className="space-y-4">
          <dl className="grid grid-cols-1 gap-3 rounded-lg border border-line bg-panel-inset p-3.5 text-xs sm:grid-cols-2">
            <div>
              <dt className="text-muted">{copy.sheetHostname}</dt>
              <dd className="mt-1 break-all font-mono text-ink">{dnsCheck.hostname}</dd>
            </div>
            <div>
              <dt className="text-muted">{copy.sheetRecordType}</dt>
              <dd className="mt-1 font-mono text-ink">{dnsCheck.record_type}</dd>
            </div>
            <div>
              <dt className="text-muted">{copy.sheetResolver}</dt>
              <dd className="mt-1 font-mono text-ink">
                {localizeResolver(dnsCheck.resolver, locale)}
              </dd>
            </div>
            <div>
              <dt className="text-muted">{copy.sheetCheckedAt}</dt>
              <dd className="mt-1 flex flex-wrap items-center gap-1.5 font-mono text-ink tabular-nums">
                <span>{formatUtcDate(dnsCheck.checked_at)}</span>
                <RelativeTime value={dnsCheck.checked_at} className="text-muted" />
              </dd>
            </div>
            <div>
              <dt className="text-muted">{copy.sheetExpectedValues}</dt>
              <dd className="mt-1 break-all font-mono text-ink">
                {dnsCheck.expected_values.length > 0
                  ? dnsCheck.expected_values.join(", ")
                  : copy.sheetNoValues}
              </dd>
            </div>
            <div>
              <dt className="text-muted">{copy.sheetResolvedValues}</dt>
              <dd className="mt-1 break-all font-mono text-ink">
                {dnsCheck.resolved_values.length > 0
                  ? dnsCheck.resolved_values.join(", ")
                  : copy.sheetNoValues}
              </dd>
            </div>
            <div className="sm:col-span-2">
              <dt className="text-muted">{copy.sheetDetail}</dt>
              <dd className="mt-1 text-ink">{localizeDnsDetail(dnsCheck.detail, locale) || "—"}</dd>
            </div>
          </dl>
        </div>
      ) : null}
    </Sheet>
  )
}

export function EdgeHealthPage(_props: PluginPageProps) {
  const { locale } = useLocale()
  const copy = getEdgeHealthCopy(locale)

  const [data, setData] = useState<EdgeHealthSnapshotResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [probing, setProbing] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [tab, setTab] = useState<EdgeTab>("endpoints")
  const [selectedEndpointId, setSelectedEndpointId] = useState<string | null>(null)
  const [selectedCertId, setSelectedCertId] = useState<string | null>(null)
  const [selectedDnsId, setSelectedDnsId] = useState<string | null>(null)

  const loadSnapshot = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const payload = await apiFetch<EdgeHealthSnapshotResponse>("/plugins/edge_health/snapshot")
      setData(payload)
    } catch (err) {
      setError(err instanceof Error ? err.message : copy.errorFallback)
    } finally {
      setLoading(false)
    }
  }, [copy.errorFallback])

  useEffect(() => {
    void loadSnapshot()
  }, [loadSnapshot])

  const handleProbeNow = useCallback(async () => {
    setProbing(true)
    setError(null)
    try {
      const payload = await apiFetch<EdgeHealthSnapshotResponse>(
        "/plugins/edge_health/snapshot?refresh=true",
      )
      setData(payload)
      setNotice(formatProbeCompletedNotice(payload.summary, payload.last_probed_at, locale))
    } catch (err) {
      const msg = err instanceof Error ? err.message : copy.errorFallback
      setError(`${copy.probeFailed}: ${msg}`)
    } finally {
      setProbing(false)
    }
  }, [copy.errorFallback, copy.probeFailed, locale])

  const endpointColumns = useMemo<DataTableColumn<EndpointProbeResult>[]>(
    () => [
      {
        id: "name",
        header: copy.colName,
        minWidth: "7.5rem",
        truncate: true,
        accessor: (row) => row.name,
        cell: (row) => (
          <div className="flex min-w-0 items-center gap-1.5">
            <Activity className="h-3.5 w-3.5 shrink-0 text-accent" aria-hidden="true" />
            <span className="truncate font-medium text-ink">{row.name}</span>
          </div>
        ),
      },
      {
        id: "kind",
        header: copy.colKind,
        width: "4.5rem",
        nowrap: true,
        hideBelow: "sm",
        accessor: (row) => row.kind,
        cell: (row) => <Badge tone="neutral">{row.kind.toUpperCase()}</Badge>,
      },
      {
        id: "target",
        header: copy.colTarget,
        minWidth: "10rem",
        truncate: true,
        hideBelow: "sm",
        accessor: (row) => row.target,
        cell: (row) => <ExternalTargetValue target={row.target} />,
      },
      {
        id: "status",
        header: copy.colStatus,
        width: "6.5rem",
        nowrap: true,
        accessor: (row) => row.status,
        cell: (row) => {
          const spec = endpointStatusSpec(row.status, copy)
          return <Status value={row.status} tone={spec.tone} label={spec.label} />
        },
      },
      {
        id: "status_code",
        header: copy.colCode,
        width: "5rem",
        numeric: true,
        nowrap: true,
        hideBelow: "md",
        accessor: (row) => row.status_code ?? -1,
        cell: (row) => (
          <span className="font-mono text-xs text-ink tabular-nums">
            {row.status_code !== null ? row.status_code : "—"}
          </span>
        ),
      },
      {
        id: "latency_ms",
        header: copy.colLatency,
        width: "5.5rem",
        numeric: true,
        nowrap: true,
        accessor: (row) => row.latency_ms ?? -1,
        cell: (row) => (
          <span className="font-mono text-xs text-ink tabular-nums">
            {row.latency_ms !== null ? `${row.latency_ms.toFixed(1)} ms` : "—"}
          </span>
        ),
      },
      {
        id: "trend",
        header: copy.colTrend,
        width: "7.5rem",
        nowrap: true,
        hideBelow: "md",
        cell: (row) => {
          const spec = endpointStatusSpec(row.status, copy)
          return (
            <LatencyTrendCell
              endpoint={row}
              color={spec.sparkColor}
              locale={locale}
              copy={copy}
            />
          )
        },
      },
      {
        id: "detail",
        header: copy.colDetail,
        minWidth: "10rem",
        truncate: true,
        hideBelow: "lg",
        accessor: (row) => localizeProbeDetail(row.detail, locale),
        cell: (row) => (
          <span className="text-xs text-muted">{localizeProbeDetail(row.detail, locale)}</span>
        ),
      },
      {
        id: "inspect",
        header: "",
        width: "2rem",
        align: "right",
        nowrap: true,
        cell: () => (
          <ChevronRight className="inline-block h-3.5 w-3.5 text-muted" aria-hidden="true" />
        ),
      },
    ],
    [copy, locale],
  )

  const tlsColumns = useMemo<DataTableColumn<TlsCertResult>[]>(
    () => [
      {
        id: "domain",
        header: copy.colDomain,
        minWidth: "9.5rem",
        truncate: true,
        accessor: (row) => `${row.host}:${row.port}`,
        cell: (row) => (
          <div className="flex min-w-0 items-center gap-1.5">
            <ShieldCheck className="h-3.5 w-3.5 shrink-0 text-accent" aria-hidden="true" />
            <span className="truncate font-mono text-xs font-medium text-ink">
              {row.host}:{row.port}
            </span>
          </div>
        ),
      },
      {
        id: "subject",
        header: copy.colSubject,
        minWidth: "9rem",
        truncate: true,
        hideBelow: "md",
        accessor: (row) => formatCertSubject(row.subject),
        cell: (row) => {
          const subject = formatCertSubject(row.subject)
          return <span className="font-mono text-xs text-ink">{subject || "—"}</span>
        },
      },
      {
        id: "status",
        header: copy.colStatus,
        width: "7rem",
        nowrap: true,
        accessor: (row) => row.status,
        cell: (row) => {
          const spec = tlsStatusSpec(row.status, copy)
          return <Status value={row.status} tone={spec.tone} label={spec.label} />
        },
      },
      {
        id: "days_remaining",
        header: copy.colRemaining,
        width: "5.5rem",
        numeric: true,
        nowrap: true,
        accessor: (row) => row.days_remaining ?? -9999,
        cell: (row) => {
          if (row.days_remaining === null) {
            return <span className="text-xs text-muted">—</span>
          }
          const spec = tlsStatusSpec(row.status, copy)
          return (
            <Badge tone={spec.tone} className="tabular-nums">
              {row.days_remaining}
              {copy.daysUnit}
            </Badge>
          )
        },
      },
      {
        id: "issuer",
        header: copy.colIssuer,
        minWidth: "10rem",
        truncate: true,
        hideBelow: "md",
        accessor: (row) => formatCertIssuer(row.issuer),
        cell: (row) => {
          const issuer = formatCertIssuer(row.issuer)
          return <span className="font-mono text-xs text-muted">{issuer || "—"}</span>
        },
      },
      {
        id: "not_after",
        header: copy.colExpires,
        width: "9.5rem",
        nowrap: true,
        hideBelow: "sm",
        accessor: (row) => row.not_after ?? "",
        cell: (row) => (
          <div className="flex items-center gap-1.5 text-xs text-muted tabular-nums">
            <RelativeTime value={row.not_after} />
          </div>
        ),
      },
      {
        id: "sans",
        header: copy.colSans,
        width: "4.5rem",
        numeric: true,
        nowrap: true,
        hideBelow: "lg",
        accessor: (row) => row.sans.length,
        cell: (row) => (
          <span className="font-mono text-xs text-ink tabular-nums">{row.sans.length}</span>
        ),
      },
      {
        id: "inspect",
        header: "",
        width: "2rem",
        align: "right",
        nowrap: true,
        cell: () => (
          <ChevronRight className="inline-block h-3.5 w-3.5 text-muted" aria-hidden="true" />
        ),
      },
    ],
    [copy],
  )

  const dnsColumns = useMemo<DataTableColumn<DnsCheckResult>[]>(
    () => [
      {
        id: "hostname",
        header: copy.colHostname,
        minWidth: "8rem",
        truncate: true,
        accessor: (row) => row.hostname,
        cell: (row) => (
          <div className="flex min-w-0 items-center gap-1.5">
            <Network className="h-3.5 w-3.5 shrink-0 text-accent" aria-hidden="true" />
            <span className="truncate font-mono text-xs font-medium text-ink">{row.hostname}</span>
          </div>
        ),
      },
      {
        id: "record_type",
        header: copy.colRecordType,
        width: "4.5rem",
        nowrap: true,
        hideBelow: "sm",
        accessor: (row) => row.record_type,
        cell: (row) => <Badge tone="neutral">{row.record_type}</Badge>,
      },
      {
        id: "status",
        header: copy.colStatus,
        width: "6.5rem",
        nowrap: true,
        accessor: (row) => row.status,
        cell: (row) => {
          const spec = dnsStatusSpec(row.status, copy)
          return <Status value={row.status} tone={spec.tone} label={spec.label} />
        },
      },
      {
        id: "latency_ms",
        header: copy.colLatency,
        width: "5.5rem",
        numeric: true,
        nowrap: true,
        accessor: (row) => row.latency_ms ?? -1,
        cell: (row) => (
          <span className="font-mono text-xs text-ink tabular-nums">
            {row.latency_ms !== null ? `${row.latency_ms.toFixed(1)} ms` : "—"}
          </span>
        ),
      },
      {
        id: "resolver",
        header: copy.colResolver,
        width: "8rem",
        truncate: true,
        hideBelow: "sm",
        accessor: (row) => localizeResolver(row.resolver, locale),
        cell: (row) => (
          <span className="font-mono text-xs text-muted">
            {localizeResolver(row.resolver, locale)}
          </span>
        ),
      },
      {
        id: "expected_values",
        header: copy.colExpected,
        minWidth: "8rem",
        truncate: true,
        hideBelow: "md",
        accessor: (row) => row.expected_values.join(", "),
        cell: (row) => (
          <span className="font-mono text-xs text-muted">
            {row.expected_values.length > 0 ? row.expected_values.join(", ") : "—"}
          </span>
        ),
      },
      {
        id: "resolved_values",
        header: copy.colResolved,
        minWidth: "8rem",
        truncate: true,
        hideBelow: "sm",
        accessor: (row) => row.resolved_values.join(", "),
        cell: (row) => (
          <span className="font-mono text-xs text-ink">
            {row.resolved_values.length > 0 ? row.resolved_values.join(", ") : "—"}
          </span>
        ),
      },
      {
        id: "inspect",
        header: "",
        width: "2rem",
        align: "right",
        nowrap: true,
        cell: () => (
          <ChevronRight className="inline-block h-3.5 w-3.5 text-muted" aria-hidden="true" />
        ),
      },
    ],
    [copy, locale],
  )

  if (loading && !data) {
    return <StatePanel kind="loading" title={copy.loadingTitle} />
  }

  if (error && !data) {
    return (
      <StatePanel kind="error" title={copy.errorTitle} description={error} onRetry={loadSnapshot} />
    )
  }

  if (data && !data.configured) {
    return (
      <StatePanel
        kind="empty"
        title={copy.unconfiguredTitle}
        description={copy.unconfiguredDescription}
      />
    )
  }

  const summary = data!.summary
  const targets = data?.targets ?? []
  const certs = data?.tls_certs ?? []
  const dnsChecks = data?.dns_checks ?? []

  const selectedEndpoint =
    selectedEndpointId !== null ? (targets.find((item) => item.id === selectedEndpointId) ?? null) : null
  const selectedCert =
    selectedCertId !== null ? (certs.find((item) => item.id === selectedCertId) ?? null) : null
  const selectedDns =
    selectedDnsId !== null ? (dnsChecks.find((item) => item.id === selectedDnsId) ?? null) : null

  const latencies = targets
    .map((t) => t.latency_ms)
    .filter((v): v is number => v !== null)
  const avgLatency =
    latencies.length > 0 ? latencies.reduce((acc, v) => acc + v, 0) / latencies.length : null
  const dnsHealthy = Math.max(0, summary.dns_total - summary.dns_failing)
  const hasDangerIssue = summary.issues.some((item) => item.severity === "danger")
  const certAlertCount = certs.filter((c) => c.status !== "healthy").length

  return (
    <div className="space-y-4">
      <PageHeader
        title={copy.title}
        meta={
          <div className="flex flex-wrap items-center gap-2 text-xs tabular-nums" data-testid="edge-header-meta">
            {summary.issues.length === 0 ? (
              <Status value="healthy" variant="dot" label={copy.allHealthy} />
            ) : (
              <Badge tone={hasDangerIssue ? "danger" : "warning"}>
                {summary.issues.length} {copy.issuesBadge}
              </Badge>
            )}
            {summary.targets_degraded > 0 ? (
              <Badge tone="warning">
                {summary.targets_degraded} {copy.degradedBadge}
              </Badge>
            ) : null}
            {summary.targets_down > 0 ? (
              <Badge tone="danger">
                {summary.targets_down} {copy.downBadge}
              </Badge>
            ) : null}
            {certAlertCount > 0 ? (
              <Badge tone={summary.certs_expired > 0 ? "danger" : "warning"}>
                {certAlertCount} {copy.certsAlertBadge}
              </Badge>
            ) : null}
            {summary.dns_failing > 0 ? (
              <Badge tone="danger">
                {summary.dns_failing} {copy.dnsAlertBadge}
              </Badge>
            ) : null}
            {data?.last_probed_at ? (
              <>
                <span className="text-muted/50" aria-hidden="true">·</span>
                <span className="inline-flex items-center gap-1 text-muted">
                  <span>{copy.lastProbed}</span>
                  <RelativeTime value={data.last_probed_at} />
                </span>
              </>
            ) : null}
          </div>
        }
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <Button
              type="button"
              variant="primary"
              size="small"
              disabled={probing || loading}
              onClick={() => void handleProbeNow()}
              data-testid="edge-probe-now-btn"
            >
              {probing ? (
                <RefreshCw className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
              ) : (
                <Play className="h-3.5 w-3.5" aria-hidden="true" />
              )}
              <span>{probing ? copy.probing : copy.probeNow}</span>
            </Button>
            <Button
              type="button"
              variant="secondary"
              size="small"
              aria-label={copy.refresh}
              title={copy.refresh}
              disabled={loading || probing}
              onClick={() => void loadSnapshot()}
              className="h-8 w-8 p-0"
              data-testid="edge-refresh-btn"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} aria-hidden="true" />
            </Button>
          </div>
        }
      />

      {notice ? (
        <div
          role="status"
          data-testid="edge-action-notice"
          className="flex items-center justify-between gap-3 rounded-lg border border-success/25 bg-success-soft px-3.5 py-2 text-xs text-success-ink"
        >
          <span>{notice}</span>
          <button type="button" onClick={() => setNotice(null)} className="font-medium hover:underline">
            {copy.close}
          </button>
        </div>
      ) : null}

      {error ? (
        <div role="alert" className="rounded-lg border border-danger/25 bg-danger-soft px-3.5 py-2.5 text-xs text-danger-ink">
          {error}
        </div>
      ) : null}

      <StatGrid data-testid="edge-stat-grid">
        <StatTile
          label={copy.statEndpoints}
          value={`${summary.targets_healthy} / ${summary.targets_total}`}
          detail={`${summary.targets_degraded} / ${summary.targets_down} ${copy.statDegradedDown}`}
          tone={
            summary.targets_down > 0
              ? "danger"
              : summary.targets_degraded > 0
                ? "warning"
                : "success"
          }
        />
        <StatTile
          label={copy.statTlsExpiry}
          value={
            summary.min_cert_days_remaining !== null
              ? `${summary.min_cert_days_remaining}${copy.daysUnit}`
              : "—"
          }
          detail={`${summary.certs_expiring_soon} / ${summary.certs_expired} ${copy.statCertSummary}`}
          tone={
            summary.certs_expired > 0
              ? "danger"
              : summary.certs_expiring_soon > 0
                ? "warning"
                : "default"
          }
        />
        <StatTile
          label={copy.statDnsHealth}
          value={`${dnsHealthy} / ${summary.dns_total}`}
          detail={`${summary.dns_failing} ${copy.statDnsFailing}`}
          tone={summary.dns_failing > 0 ? "danger" : "default"}
        />
        <StatTile
          label={copy.statAvgLatency}
          value={avgLatency !== null ? `${avgLatency.toFixed(1)} ms` : "—"}
          detail={`${latencies.length} ${copy.statLatencySamples}`}
        />
      </StatGrid>

      <div className="flex items-center gap-1 overflow-x-auto border-b border-line" role="tablist">
        {(
          [
            { id: "endpoints", label: copy.tabEndpoints, count: targets.length, icon: Globe },
            { id: "tls", label: copy.tabTls, count: certs.length, icon: ShieldCheck },
            { id: "dns", label: copy.tabDns, count: dnsChecks.length, icon: Network },
          ] as const
        ).map(({ id, label, count, icon: Icon }) => (
          <button
            key={id}
            type="button"
            role="tab"
            aria-selected={tab === id}
            onClick={() => setTab(id)}
            className={`-mb-px inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap border-b-2 px-3 py-2 text-xs font-medium transition-colors ${
              tab === id
                ? "border-accent text-ink"
                : "border-transparent text-muted hover:text-ink"
            }`}
          >
            <Icon className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
            <span>{label}</span>
            <span className="rounded bg-panel-inset px-1.5 py-0.5 text-[11px] text-muted tabular-nums">
              {count}
            </span>
          </button>
        ))}
      </div>

      {tab === "endpoints" ? (
        <DataTable
          columns={endpointColumns}
          rows={targets}
          rowKey={(row) => row.id}
          density="compact"
          searchable
          searchPlaceholder={copy.searchEndpoints}
          toolbar={
            <TriagePluginPill
              pluginId="endpoint_triage"
              label={copy.triageEndpointAction}
              testId="edge-endpoints-triage-link"
            />
          }
          loading={loading}
          emptyTitle={copy.emptyEndpoints}
          onRowClick={(row) => setSelectedEndpointId(row.id)}
          data-testid="edge-endpoints-table"
        />
      ) : null}

      {tab === "tls" ? (
        <DataTable
          columns={tlsColumns}
          rows={certs}
          rowKey={(row) => row.id}
          density="compact"
          searchable
          searchPlaceholder={copy.searchTls}
          toolbar={
            <TriagePluginPill
              pluginId="endpoint_triage"
              label={copy.triageEndpointAction}
              testId="edge-tls-triage-link"
            />
          }
          loading={loading}
          emptyTitle={copy.emptyTls}
          onRowClick={(row) => setSelectedCertId(row.id)}
          data-testid="edge-tls-table"
        />
      ) : null}

      {tab === "dns" ? (
        <DataTable
          columns={dnsColumns}
          rows={dnsChecks}
          rowKey={(row) => row.id}
          density="compact"
          searchable
          searchPlaceholder={copy.searchDns}
          toolbar={
            <TriagePluginPill
              pluginId="dns_cache_ops"
              label={copy.triageDnsAction}
              testId="edge-dns-triage-link"
            />
          }
          loading={loading}
          emptyTitle={copy.emptyDns}
          onRowClick={(row) => setSelectedDnsId(row.id)}
          data-testid="edge-dns-table"
        />
      ) : null}

      <EndpointDetailSheet
        endpoint={selectedEndpoint}
        onClose={() => setSelectedEndpointId(null)}
        locale={locale}
        copy={copy}
      />

      <TlsDetailSheet
        cert={selectedCert}
        onClose={() => setSelectedCertId(null)}
        locale={locale}
        copy={copy}
      />

      <DnsDetailSheet
        dnsCheck={selectedDns}
        onClose={() => setSelectedDnsId(null)}
        locale={locale}
        copy={copy}
      />
    </div>
  )
}
