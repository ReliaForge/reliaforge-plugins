import {
  Badge,
  Button,
  PluginLink,
  RelativeTime,
  Sheet,
  Status,
  type BadgeProps,
} from "@reliaforge/plugin-sdk"
import { ArrowRight, BellOff } from "lucide-react"
import type { ObservabilityCopy } from "./i18n"
import type {
  AlertCorrelationResponse,
  AlertItem,
  ProviderCorrelationStatus,
} from "./types"

function providerTone(status: ProviderCorrelationStatus | undefined): NonNullable<BadgeProps["tone"]> {
  if (status === "ok") return "success"
  if (status === "error") return "danger"
  return "neutral"
}

function providerLabel(
  status: ProviderCorrelationStatus | undefined,
  copy: ObservabilityCopy,
): string {
  if (status === "ok") return copy.corrStatusOk
  if (status === "error") return copy.corrStatusError
  return copy.corrStatusUnavailable
}

function formatRatioPercent(ratio: number | null | undefined): string {
  if (ratio === null || ratio === undefined || Number.isNaN(ratio)) return "—"
  return `${(ratio * 100).toFixed(1)}%`
}

function ProviderEmptyFallback({
  status,
  noMatchText,
  copy,
}: {
  status: ProviderCorrelationStatus | undefined
  noMatchText: string
  copy: ObservabilityCopy
}) {
  if (status === "error") {
    return <p className="text-xs text-danger-ink">{copy.triageProviderError}</p>
  }
  if (status === "unavailable" || !status) {
    return <p className="text-xs text-muted">{copy.triageUnavailable}</p>
  }
  return <p className="text-xs text-muted">{noMatchText}</p>
}

interface AlertTriageSheetProps {
  open: boolean
  alert: AlertItem | null
  readOnly: boolean
  correlation: AlertCorrelationResponse | null
  loading: boolean
  error: string | null
  copy: ObservabilityCopy
  onClose: () => void
  onRetry: () => void
  onSilenceAlert: (alert: AlertItem) => void
}

export function AlertTriageSheet({
  open,
  alert,
  readOnly,
  correlation,
  loading,
  error,
  copy,
  onClose,
  onRetry,
  onSilenceAlert,
}: AlertTriageSheetProps) {
  const labelEntries = Object.entries(alert?.labels ?? {})
  const kubeStatus = correlation?.provider_statuses.kubernetes
  const argoStatus = correlation?.provider_statuses.argocd
  const proxmoxStatus = correlation?.provider_statuses.proxmox

  const kubeNs = correlation?.kubernetes?.namespace || alert?.namespace || alert?.labels?.namespace || ""
  const kubePod =
    correlation?.kubernetes?.pod
    || alert?.labels?.pod
    || alert?.labels?.pod_name
    || alert?.labels?.job_name
    || ""
  const kubeTo =
    kubeNs || kubePod
      ? `?tab=pods${kubeNs ? `&ns=${encodeURIComponent(kubeNs)}` : ""}${kubePod ? `&pod=${encodeURIComponent(kubePod)}` : ""}`
      : "?tab=pods"

  const argoApp =
    correlation?.argocd?.name
    || alert?.labels?.argocd_app
    || alert?.labels?.app_kubernetes_io_instance
    || alert?.labels?.app_kubernetes_io_name
    || alert?.labels?.app
    || ""
  const argoTo = argoApp ? `?app=${encodeURIComponent(argoApp)}` : ""

  const rawVmid = correlation?.proxmox?.guest?.vmid ?? alert?.labels?.vmid?.trim()
  const proxmoxHost = correlation?.proxmox?.host || alert?.labels?.node || alert?.labels?.host || ""
  const proxmoxTo = rawVmid
    ? `?vmid=${encodeURIComponent(String(rawVmid))}`
    : proxmoxHost
      ? `?node=${encodeURIComponent(proxmoxHost)}`
      : ""

  return (
    <Sheet
      open={open}
      onClose={onClose}
      title={alert ? `${copy.triageHeading} · ${alert.alertname}` : copy.triageHeading}
      size="lg"
      data-testid="alert-triage-sheet"
    >
      {alert ? (
        <div data-rf-plugin="observability" className="space-y-4">
          <div className="space-y-3 rounded-lg border border-line bg-panel-inset p-3.5">
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div className="space-y-1">
                <div className="text-xs font-semibold text-ink">{copy.triageAlertSummary}</div>
                <div className="flex flex-wrap items-center gap-2 text-xs">
                  <Status value={alert.severity} />
                  <Status value={alert.state} />
                  <span className="text-muted">
                    {copy.triageStarted}: <RelativeTime value={alert.starts_at} />
                  </span>
                </div>
                {alert.summary ? <p className="text-xs text-ink">{alert.summary}</p> : null}
              </div>

              <Button
                type="button"
                variant="secondary"
                size="small"
                disabled={readOnly}
                onClick={() => {
                  onClose()
                  onSilenceAlert(alert)
                }}
              >
                <BellOff className="h-3.5 w-3.5" aria-hidden="true" />
                {copy.triageQuickSilence}
              </Button>
            </div>

            {labelEntries.length > 0 ? (
              <div className="space-y-1">
                <div className="text-[11px] font-medium text-muted">{copy.triageLabels}</div>
                <div className="flex flex-wrap gap-1.5">
                  {labelEntries.map(([key, value]) => (
                    <span
                      key={key}
                      className="rounded border border-line bg-panel px-1.5 py-0.5 font-mono text-[11px] text-ink"
                    >
                      {key}={value}
                    </span>
                  ))}
                </div>
              </div>
            ) : null}
          </div>

          {loading ? (
            <p className="text-xs text-muted">{copy.triageLoading}</p>
          ) : error ? (
            <div
              role="alert"
              className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-danger/25 bg-danger-soft px-3 py-2 text-xs text-danger-ink"
            >
              <span>{error}</span>
              <Button type="button" variant="secondary" size="small" onClick={onRetry}>
                {copy.triageRetry}
              </Button>
            </div>
          ) : (
            <div className="space-y-3">
              <section
                data-testid="triage-kubernetes"
                className="space-y-2.5 rounded-lg border border-line bg-panel p-3.5"
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <h3 className="text-xs font-semibold text-ink">{copy.triageKubeTitle}</h3>
                    <Badge tone={providerTone(kubeStatus)}>
                      {providerLabel(kubeStatus, copy)}
                    </Badge>
                  </div>
                  <PluginLink
                    pluginId="kubernetes"
                    to={kubeTo}
                    className="inline-flex items-center gap-1 text-xs font-medium text-accent hover:underline"
                  >
                    <span>{copy.openPlugin}</span>
                    <ArrowRight className="h-3 w-3" aria-hidden="true" />
                  </PluginLink>
                </div>

                {correlation?.kubernetes ? (
                  <div className="space-y-2 text-xs">
                    <div className="grid gap-2 sm:grid-cols-2">
                      <div>
                        <span className="text-muted">{copy.triagePod}: </span>
                        <span className="font-mono font-medium text-ink">
                          {correlation.kubernetes.namespace}/{correlation.kubernetes.pod}
                        </span>
                      </div>
                      <div className="flex items-center gap-1.5">
                        <span className="text-muted">{copy.triagePhase}:</span>
                        <Status value={correlation.kubernetes.phase} />
                        <span className="text-muted">({correlation.kubernetes.ready})</span>
                      </div>
                      <div>
                        <span className="text-muted">{copy.triageRestarts}: </span>
                        <span className="tabular-nums font-medium text-ink">
                          {correlation.kubernetes.restarts}
                        </span>
                      </div>
                      {correlation.kubernetes.node_name ? (
                        <div>
                          <span className="text-muted">{copy.triageNode}: </span>
                          <span className="font-mono text-ink">{correlation.kubernetes.node_name}</span>
                        </div>
                      ) : null}
                      {correlation.kubernetes.waiting_reason ? (
                        <div>
                          <span className="text-muted">{copy.triageWaitingReason}: </span>
                          <Badge tone="danger">{correlation.kubernetes.waiting_reason}</Badge>
                        </div>
                      ) : null}
                      {correlation.kubernetes.last_terminated_at ? (
                        <div>
                          <span className="text-muted">{copy.triageLastTerminated}: </span>
                          <RelativeTime value={correlation.kubernetes.last_terminated_at} />
                        </div>
                      ) : null}
                    </div>

                    {correlation.kubernetes.warning_events.length > 0 ? (
                      <div className="space-y-1 border-t border-line pt-2">
                        <div className="text-[11px] font-medium text-muted">
                          {copy.triageWarningEvents}
                        </div>
                        <ul className="space-y-1">
                          {correlation.kubernetes.warning_events.map((ev, idx) => (
                            <li
                              key={`${ev.reason}-${idx}`}
                              className="rounded border border-warning/25 bg-warning-soft/50 px-2.5 py-1.5 text-[11px] text-ink"
                            >
                              <span className="font-semibold">{ev.reason || ev.type}</span>
                              {ev.count > 1 ? ` (×${ev.count})` : ""}: {ev.message}
                            </li>
                          ))}
                        </ul>
                      </div>
                    ) : null}
                  </div>
                ) : (
                  <ProviderEmptyFallback
                    status={kubeStatus}
                    noMatchText={copy.triageNoMatchKube}
                    copy={copy}
                  />
                )}
              </section>

              <section
                data-testid="triage-argocd"
                className="space-y-2.5 rounded-lg border border-line bg-panel p-3.5"
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <h3 className="text-xs font-semibold text-ink">{copy.triageArgoTitle}</h3>
                    <Badge tone={providerTone(argoStatus)}>
                      {providerLabel(argoStatus, copy)}
                    </Badge>
                  </div>
                  <PluginLink
                    pluginId="gitops_argocd"
                    to={argoTo}
                    className="inline-flex items-center gap-1 text-xs font-medium text-accent hover:underline"
                  >
                    <span>{copy.openPlugin}</span>
                    <ArrowRight className="h-3 w-3" aria-hidden="true" />
                  </PluginLink>
                </div>

                {correlation?.argocd ? (
                  <div className="grid gap-2 text-xs sm:grid-cols-2">
                    <div>
                      <span className="text-muted">{copy.triageApp}: </span>
                      <span className="font-mono font-medium text-ink">{correlation.argocd.name}</span>
                    </div>
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="text-muted">{copy.triageSync}:</span>
                      <Status value={correlation.argocd.sync_status} />
                      <span className="text-muted">{copy.triageHealth}:</span>
                      <Status value={correlation.argocd.health_status} />
                    </div>
                    {correlation.argocd.revision ? (
                      <div>
                        <span className="text-muted">{copy.triageRevision}: </span>
                        <code className="font-mono text-ink">
                          {correlation.argocd.revision.slice(0, 12)}
                        </code>
                      </div>
                    ) : null}
                    <div className="flex items-center gap-2">
                      <span className="text-muted">{copy.triageSelfHeal}: </span>
                      <Badge tone={correlation.argocd.self_heal ? "info" : "neutral"}>
                        {correlation.argocd.self_heal ? copy.triageEnabled : copy.triageDisabled}
                      </Badge>
                      {correlation.argocd.out_of_sync_count > 0 ? (
                        <span className="tabular-nums text-warning-ink">
                          ({copy.triageOutOfSync}: {correlation.argocd.out_of_sync_count})
                        </span>
                      ) : null}
                    </div>
                  </div>
                ) : (
                  <ProviderEmptyFallback
                    status={argoStatus}
                    noMatchText={copy.triageNoMatchArgo}
                    copy={copy}
                  />
                )}
              </section>

              <section
                data-testid="triage-proxmox"
                className="space-y-2.5 rounded-lg border border-line bg-panel p-3.5"
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <h3 className="text-xs font-semibold text-ink">{copy.triageProxmoxTitle}</h3>
                    <Badge tone={providerTone(proxmoxStatus)}>
                      {providerLabel(proxmoxStatus, copy)}
                    </Badge>
                  </div>
                  <PluginLink
                    pluginId="proxmox"
                    to={proxmoxTo}
                    className="inline-flex items-center gap-1 text-xs font-medium text-accent hover:underline"
                  >
                    <span>{copy.openPlugin}</span>
                    <ArrowRight className="h-3 w-3" aria-hidden="true" />
                  </PluginLink>
                </div>

                {correlation?.proxmox ? (
                  <div className="space-y-2 text-xs">
                    <div className="grid gap-2 sm:grid-cols-2">
                      <div className="flex items-center gap-1.5">
                        <span className="text-muted">{copy.triageHost}:</span>
                        <span className="font-mono font-medium text-ink">
                          {correlation.proxmox.host}
                        </span>
                        <Status value={correlation.proxmox.status} />
                      </div>
                      <div className="tabular-nums">
                        <span className="text-muted">{copy.triageCpu}: </span>
                        <span className="font-medium text-ink">
                          {formatRatioPercent(correlation.proxmox.cpu_ratio)}
                        </span>
                        <span className="text-muted"> · {copy.triageMemory}: </span>
                        <span className="font-medium text-ink">
                          {formatRatioPercent(correlation.proxmox.mem_ratio)}
                        </span>
                      </div>
                    </div>

                    {correlation.proxmox.guest ? (
                      <div className="rounded border border-line bg-panel-inset px-2.5 py-1.5">
                        <span className="text-muted">{copy.triageGuest}: </span>
                        <span className="font-mono font-medium text-ink">
                          {correlation.proxmox.guest.kind.toUpperCase()} {correlation.proxmox.guest.vmid} ({correlation.proxmox.guest.name})
                        </span>
                        <span className="ml-2">
                          <Status value={correlation.proxmox.guest.status} />
                        </span>
                      </div>
                    ) : null}
                  </div>
                ) : (
                  <ProviderEmptyFallback
                    status={proxmoxStatus}
                    noMatchText={copy.triageNoMatchProxmox}
                    copy={copy}
                  />
                )}
              </section>
            </div>
          )}
        </div>
      ) : null}
    </Sheet>
  )
}
