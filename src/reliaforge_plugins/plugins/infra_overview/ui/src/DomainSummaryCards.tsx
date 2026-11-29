import { Badge, PluginLink, Status } from "@reliaforge/plugin-sdk"
import { ArrowRight, Container, Globe, HardDrive } from "lucide-react"
import type { ReactNode } from "react"
import type { InfraCopy } from "./i18n"
import type {
  DockerOverviewSummary,
  EdgeHealthOverviewSummary,
  InfraSnapshotResponse,
  ProviderSummary,
  StorageBackupOverviewSummary,
} from "./types"

function resolveStatusLabel(status: string, copy: InfraCopy): string {
  if (status === "healthy") return copy.statusHealthy
  if (status === "degraded") return copy.statusDegraded
  return copy.statusUnavailable
}

function deriveDockerStatus(
  summary: DockerOverviewSummary,
  provider?: ProviderSummary,
): string {
  if (provider?.status) return provider.status
  if (!summary.configured) return "unavailable"
  if (summary.containers_unhealthy > 0 || summary.stacks_healthy < summary.stacks_total) {
    return "degraded"
  }
  return "healthy"
}

function deriveEdgeStatus(
  summary: EdgeHealthOverviewSummary,
  provider?: ProviderSummary,
): string {
  if (provider?.status) return provider.status
  if (!summary.configured) return "unavailable"
  if (
    summary.targets_degraded > 0
    || summary.targets_down > 0
    || summary.certs_expiring_soon > 0
    || summary.certs_expired > 0
    || summary.dns_failing > 0
  ) {
    return "degraded"
  }
  return "healthy"
}

function deriveStorageStatus(
  summary: StorageBackupOverviewSummary,
  provider?: ProviderSummary,
): string {
  if (provider?.status) return provider.status
  if (!summary.configured) return "unavailable"
  if (
    summary.mounts_unhealthy > 0
    || summary.pools_degraded > 0
    || summary.backups_stale > 0
    || summary.backups_failed > 0
  ) {
    return "degraded"
  }
  return "healthy"
}

function MetricCell({
  label,
  value,
  detail,
  tone = "default",
}: {
  label: string
  value: string
  detail?: string
  tone?: "default" | "warning" | "danger"
}) {
  const valueClass = tone === "danger"
    ? "text-danger-ink"
    : tone === "warning"
      ? "text-warning-ink"
      : "text-ink"

  return (
    <div className="min-w-0 rounded-md border border-line/70 bg-panel-inset/45 px-2.5 py-2">
      <div className="truncate text-[11px] font-medium text-muted">{label}</div>
      <div className={`mt-0.5 truncate text-sm font-semibold tabular-nums ${valueClass}`}>
        {value}
      </div>
      {detail ? (
        <div className="mt-0.5 truncate text-[11px] tabular-nums text-muted">{detail}</div>
      ) : null}
    </div>
  )
}

function DomainCardShell({
  pluginId,
  title,
  icon,
  status,
  extraBadge,
  configured,
  copy,
  children,
}: {
  pluginId: string
  title: string
  icon: ReactNode
  status: string
  extraBadge?: ReactNode
  configured: boolean
  copy: InfraCopy
  children: ReactNode
}) {
  return (
    <article
      data-testid={`domain-card-${pluginId}`}
      className="overflow-hidden rounded-lg border border-line bg-panel shadow-panel"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line bg-panel-inset px-3.5 py-2">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          {icon}
          <h3 className="truncate text-xs font-semibold text-ink">{title}</h3>
          <Status
            value={status === "unavailable" ? "unknown" : status}
            variant="badge"
            label={resolveStatusLabel(status, copy)}
          />
          {extraBadge}
        </div>
        <PluginLink
          pluginId={pluginId}
          to=""
          className="inline-flex shrink-0 items-center gap-1 text-xs font-medium text-accent hover:underline"
        >
          <span>{copy.openPlugin}</span>
          <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
        </PluginLink>
      </div>
      <div className="p-3">
        {configured ? (
          children
        ) : (
          <p className="py-2 text-xs text-muted">{copy.notConfigured}</p>
        )}
      </div>
    </article>
  )
}

function DockerDomainCard({
  docker,
  provider,
  copy,
}: {
  docker: DockerOverviewSummary
  provider?: ProviderSummary
  copy: InfraCopy
}) {
  const status = deriveDockerStatus(docker, provider)
  const anomalyTone = docker.containers_unhealthy > 0
    ? "danger"
    : docker.containers_exited > 0
      ? "warning"
      : "default"

  return (
    <DomainCardShell
      pluginId="docker_compose"
      title={copy.dockerCardTitle}
      icon={<Container className="h-3.5 w-3.5 shrink-0 text-accent" aria-hidden="true" />}
      status={status}
      extraBadge={docker.configured && docker.read_only ? (
        <Badge tone="neutral">{copy.readOnlyBadge}</Badge>
      ) : null}
      configured={docker.configured}
      copy={copy}
    >
      <div className="grid grid-cols-3 gap-2">
        <MetricCell
          label={copy.stacksLabel}
          value={`${docker.stacks_healthy} / ${docker.stacks_total}`}
          tone={docker.stacks_healthy < docker.stacks_total ? "warning" : "default"}
        />
        <MetricCell
          label={copy.containersLabel}
          value={`${docker.containers_running} / ${docker.containers_total}`}
          detail={copy.runningWord}
        />
        <MetricCell
          label={copy.unhealthyWord}
          value={String(docker.containers_unhealthy)}
          detail={`${docker.containers_exited} ${copy.exitedWord}`}
          tone={anomalyTone}
        />
      </div>
    </DomainCardShell>
  )
}

function EdgeHealthDomainCard({
  edge,
  provider,
  copy,
}: {
  edge: EdgeHealthOverviewSummary
  provider?: ProviderSummary
  copy: InfraCopy
}) {
  const status = deriveEdgeStatus(edge, provider)
  const targetsTone = edge.targets_down > 0
    ? "danger"
    : edge.targets_degraded > 0
      ? "warning"
      : "default"
  const tlsTone = edge.certs_expired > 0
    ? "danger"
    : edge.certs_expiring_soon > 0
      ? "warning"
      : "default"
  const dnsHealthy = Math.max(edge.dns_total - edge.dns_failing, 0)

  return (
    <DomainCardShell
      pluginId="edge_health"
      title={copy.edgeCardTitle}
      icon={<Globe className="h-3.5 w-3.5 shrink-0 text-accent" aria-hidden="true" />}
      status={status}
      configured={edge.configured}
      copy={copy}
    >
      <div className="grid grid-cols-3 gap-2">
        <MetricCell
          label={copy.targetsLabel}
          value={`${edge.targets_healthy} / ${edge.targets_total}`}
          detail={
            edge.targets_down > 0
              ? `${edge.targets_down} ${copy.downWord}`
              : edge.targets_degraded > 0
                ? `${edge.targets_degraded} ${copy.degradedWord}`
                : copy.healthyWord
          }
          tone={targetsTone}
        />
        <MetricCell
          label={copy.tlsCertsLabel}
          value={
            edge.min_cert_days_remaining !== null
              ? `${edge.min_cert_days_remaining}${copy.daysUnit}`
              : copy.noCertData
          }
          detail={
            edge.certs_expired > 0
              ? `${edge.certs_expired} ${copy.expiredWord}`
              : edge.certs_expiring_soon > 0
                ? `${edge.certs_expiring_soon} ${copy.expiringWord}`
                : `${edge.certs_total} ${copy.certsWord}`
          }
          tone={tlsTone}
        />
        <MetricCell
          label={copy.dnsLabel}
          value={`${dnsHealthy} / ${edge.dns_total}`}
          detail={
            edge.dns_failing > 0
              ? `${edge.dns_failing} ${copy.failingWord}`
              : copy.healthyWord
          }
          tone={edge.dns_failing > 0 ? "danger" : "default"}
        />
      </div>
    </DomainCardShell>
  )
}

function StorageBackupDomainCard({
  storage,
  provider,
  copy,
}: {
  storage: StorageBackupOverviewSummary
  provider?: ProviderSummary
  copy: InfraCopy
}) {
  const status = deriveStorageStatus(storage, provider)
  const poolsHealthy = Math.max(storage.pools_total - storage.pools_degraded, 0)
  const hasMounts = storage.mounts_total > 0
  const hasPools = storage.pools_total > 0
  const hasBackups = storage.backups_total > 0
  const backupTone = !hasBackups
    ? "default"
    : storage.backups_failed > 0
      ? "danger"
      : storage.backups_stale > 0
        ? "warning"
        : "default"
  const backupDetail = !hasBackups
    ? undefined
    : storage.backups_failed > 0
      ? `${storage.backups_failed} ${copy.failedWord}`
      : storage.backups_stale > 0
        ? `${storage.backups_stale} ${copy.staleWord}`
        : copy.freshWord

  return (
    <DomainCardShell
      pluginId="storage_backup"
      title={copy.storageCardTitle}
      icon={<HardDrive className="h-3.5 w-3.5 shrink-0 text-accent" aria-hidden="true" />}
      status={status}
      configured={storage.configured}
      copy={copy}
    >
      <div className="grid grid-cols-3 gap-2">
        <MetricCell
          label={copy.mountsLabel}
          value={hasMounts ? `${storage.mounts_healthy} / ${storage.mounts_total}` : copy.noCertData}
          detail={
            !hasMounts
              ? undefined
              : storage.mounts_unhealthy > 0
                ? `${storage.mounts_unhealthy} ${copy.unhealthyWord}`
                : copy.healthyWord
          }
          tone={hasMounts && storage.mounts_unhealthy > 0 ? "danger" : "default"}
        />
        <MetricCell
          label={copy.poolsLabel}
          value={hasPools ? `${poolsHealthy} / ${storage.pools_total}` : copy.noCertData}
          detail={
            !hasPools
              ? undefined
              : storage.pools_degraded > 0
                ? `${storage.pools_degraded} ${copy.degradedWord}`
                : copy.healthyWord
          }
          tone={hasPools && storage.pools_degraded > 0 ? "danger" : "default"}
        />
        <MetricCell
          label={copy.backupsLabel}
          value={hasBackups ? `${storage.backups_fresh} / ${storage.backups_total}` : copy.noCertData}
          detail={backupDetail}
          tone={backupTone}
        />
      </div>
    </DomainCardShell>
  )
}

export function DomainSummaryCards({
  snapshot,
  providerMap,
  copy,
}: {
  snapshot: InfraSnapshotResponse
  providerMap: Map<string, ProviderSummary>
  copy: InfraCopy
}) {
  const showDocker = Boolean(snapshot.docker?.configured)
  const showEdge = Boolean(snapshot.edge_health?.configured)
  const showStorage = Boolean(snapshot.storage_backup?.configured)
  const count = Number(showDocker) + Number(showEdge) + Number(showStorage)

  if (count === 0) return null

  const gridClass = count === 1
    ? "grid grid-cols-1 gap-4"
    : count === 2
      ? "grid grid-cols-1 gap-4 md:grid-cols-2"
      : "grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3"

  return (
    <section aria-label={copy.domainOverviewHeading} data-testid="infra-domain-cards" className={gridClass}>
      {showDocker && snapshot.docker ? (
        <DockerDomainCard
          docker={snapshot.docker}
          provider={providerMap.get("docker_compose")}
          copy={copy}
        />
      ) : null}
      {showEdge && snapshot.edge_health ? (
        <EdgeHealthDomainCard
          edge={snapshot.edge_health}
          provider={providerMap.get("edge_health")}
          copy={copy}
        />
      ) : null}
      {showStorage && snapshot.storage_backup ? (
        <StorageBackupDomainCard
          storage={snapshot.storage_backup}
          provider={providerMap.get("storage_backup")}
          copy={copy}
        />
      ) : null}
    </section>
  )
}
