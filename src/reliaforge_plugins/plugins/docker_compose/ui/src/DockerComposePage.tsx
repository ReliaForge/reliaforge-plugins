import {
  Badge,
  Button,
  Card,
  CardContent,
  CardHeader,
  ConfirmActionDialog,
  DataTable,
  PageHeader,
  RowActions,
  StatGrid,
  StatTile,
  StatePanel,
  Status,
  apiFetch,
  useLocale,
  type ConfirmActionRequest,
  type DataTableColumn,
  type PluginPageProps,
  type RowActionItem,
  type RowActionMenuEntry,
  type SdkLocale,
  type StatusTone,
} from "@reliaforge/plugin-sdk"
import {
  Box,
  Check,
  Copy,
  Download,
  FileDiff,
  Layers,
  Play,
  RefreshCw,
  RotateCw,
  ScrollText,
  Search,
  Square,
  Terminal,
  X,
} from "lucide-react"
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { ContainerInspectSheet, type ContainerSheetTab } from "./ContainerInspectSheet"
import { StackDiffSheet } from "./StackDiffSheet"
import { getDockerCopy } from "./i18n"
import type {
  DockerActionExecuteResponse,
  DockerActionPreviewResponse,
  DockerActionType,
  DockerContainer,
  DockerContainersResponse,
  DockerStack,
  DockerStackDiffResponse,
  DockerStacksResponse,
  DockerSummaryResponse,
  DockerTargetType,
} from "./types"

type MainTab = "stacks" | "containers"
type DockerCopy = ReturnType<typeof getDockerCopy>

const SOCKET_PROXY_SNIPPET = [
  "services:",
  "  docker-socket-proxy:",
  "    image: lscr.io/linuxserver/socket-proxy:latest",
  "    environment:",
  '      CONTAINERS: "1"',
  '      IMAGES: "1"',
  '      INFO: "1"',
  '      POST: "0"',
  "    volumes:",
  "      - /var/run/docker.sock:/var/run/docker.sock:ro",
  "    ports:",
  '      - "127.0.0.1:2375:2375"',
  "",
  "# ReliaForge environment",
  "RELIAFORGE_DOCKER_COMPOSE_API_URL=http://docker-socket-proxy:2375",
  "RELIAFORGE_DOCKER_COMPOSE_READ_ONLY=true",
].join("\n")

function resolveDockerStatus(
  value: string,
  copy: DockerCopy,
): { tone?: StatusTone; label?: string } {
  const norm = value.trim().toLowerCase()
  if (norm === "stopped") return { tone: "neutral", label: copy.statusStopped }
  if (norm === "healthy") return { tone: "success", label: copy.statusHealthy }
  if (norm === "running") return { tone: "success", label: copy.statusRunning }
  if (norm === "degraded") return { tone: "danger", label: copy.statusDegraded }
  if (norm === "unhealthy") return { tone: "danger", label: copy.statusUnhealthy }
  if (norm === "starting") return { tone: "info", label: copy.statusStarting }
  if (norm === "exited" || norm === "dead") return { tone: "warning", label: copy.statusExited }
  return {}
}

function resolveContainerDisplayStatus(
  container: DockerContainer,
  copy: DockerCopy,
): { value: string; tone?: StatusTone; label?: string } {
  const state = container.state.trim().toLowerCase()
  const health = container.health_status.trim().toLowerCase()
  if (state === "running") {
    if (health === "unhealthy") {
      return { value: "unhealthy", tone: "danger", label: copy.statusUnhealthy }
    }
    if (health === "starting") {
      return { value: "starting", tone: "info", label: copy.statusStarting }
    }
    if (health === "healthy") {
      return { value: "running", tone: "success", label: copy.statusRunningHealthy }
    }
    return { value: "running", tone: "success", label: copy.statusRunning }
  }
  const resolved = resolveDockerStatus(state, copy)
  return { value: container.state, tone: resolved.tone, label: resolved.label }
}

function formatCompactBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes)) return "—"
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 ** 2) return `${(bytes / 1024).toFixed(0)} KiB`
  if (bytes < 1024 ** 3) return `${(bytes / 1024 ** 2).toFixed(1)} MiB`
  return `${(bytes / 1024 ** 3).toFixed(2)} GiB`
}

function formatContainerResources(row: DockerContainer): string {
  const hasCpu = row.cpu_percent !== null && row.cpu_percent !== undefined
  const hasMem = row.mem_usage_bytes !== null && row.mem_usage_bytes !== undefined
  if (hasCpu && hasMem) {
    return `${row.cpu_percent!.toFixed(1)}% · ${formatCompactBytes(row.mem_usage_bytes)}`
  }
  if (hasCpu) return `${row.cpu_percent!.toFixed(1)}%`
  if (hasMem) return formatCompactBytes(row.mem_usage_bytes)
  return "—"
}

function stackPriorityRank(stack: DockerStack): number {
  if (stack.status === "degraded" || stack.containers_unhealthy > 0) return 0
  if (stack.drift_detected) return 1
  if (stack.status === "stopped") return 2
  return 3
}

function sortStacksPriority(stacks: DockerStack[]): DockerStack[] {
  return [...stacks].sort((left, right) => {
    const tierDiff = stackPriorityRank(left) - stackPriorityRank(right)
    if (tierDiff !== 0) return tierDiff
    const driftDiff = Number(Boolean(right.drift_detected)) - Number(Boolean(left.drift_detected))
    if (driftDiff !== 0) return driftDiff
    return left.name.localeCompare(right.name)
  })
}

function formatActionLabel(
  actionId: string,
  targetType: DockerTargetType,
  copy: DockerCopy,
): string {
  const normalized = actionId.trim().toLowerCase()
  if (normalized === "restart_stack") return copy.actionLabelRestartStack
  if (normalized === "pull_stack") return copy.actionLabelPullStack
  if (normalized === "recreate_stack") return copy.actionLabelRecreateStack
  if (normalized === "restart" && targetType === "stack") return copy.actionLabelRestartStack
  if (normalized === "start") return copy.actionLabelStart
  if (normalized === "stop") return copy.actionLabelStop
  if (normalized === "restart" || normalized === "restart_container") {
    return copy.actionLabelRestart
  }
  return actionId
}

function formatConfirmDescription(
  preview: DockerActionPreviewResponse,
  locale: SdkLocale,
  actionLabel: string,
): string {
  if (locale !== "zh") return preview.summary
  if (preview.target_type === "stack") {
    return `对编排栈 "${preview.target}" 执行「${actionLabel}」操作`
  }
  return `对容器 "${preview.target}" 执行「${actionLabel}」操作`
}

function RefreshActionButton({
  loading,
  label,
  onRefresh,
}: {
  loading: boolean
  label: string
  onRefresh: () => void
}) {
  return (
    <Button
      variant="secondary"
      size="small"
      aria-label={label}
      title={label}
      disabled={loading}
      onClick={onRefresh}
      className="h-8 w-8 p-0"
    >
      <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} aria-hidden="true" />
    </Button>
  )
}

function UnconfiguredDockerView({
  copy,
  loading,
  onRefresh,
}: {
  copy: DockerCopy
  loading: boolean
  onRefresh: () => void
}) {
  const [copied, setCopied] = useState(false)
  const canCopy =
    typeof navigator !== "undefined" && typeof navigator.clipboard?.writeText === "function"

  const handleCopy = async () => {
    if (!canCopy) return
    try {
      await navigator.clipboard.writeText(SOCKET_PROXY_SNIPPET)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1500)
    } catch {
      setCopied(false)
    }
  }

  return (
    <div className="min-w-0 max-w-full space-y-4">
      <PageHeader
        title={copy.title}
        description={copy.unconfiguredSubtitle}
        meta={<Status value="unconfigured" label={copy.unconfiguredBadge} />}
        actions={<RefreshActionButton loading={loading} label={copy.refreshList} onRefresh={onRefresh} />}
      />

      <StatePanel
        kind="empty"
        title={copy.unconfiguredTitle}
        description={copy.unconfiguredDescription}
        className="min-w-0 max-w-full overflow-hidden break-words [overflow-wrap:anywhere]"
      />

      <Card data-testid="docker-setup-guide" className="min-w-0 max-w-full overflow-hidden">
        <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2 space-y-0">
          <h2 className="min-w-0 text-sm font-semibold text-ink">{copy.unconfiguredSetupTitle}</h2>
          <Button
            type="button"
            variant="secondary"
            size="small"
            className="shrink-0"
            disabled={!canCopy}
            onClick={() => void handleCopy()}
          >
            {copied ? (
              <Check className="h-3.5 w-3.5 text-accent" aria-hidden="true" />
            ) : (
              <Copy className="h-3.5 w-3.5" aria-hidden="true" />
            )}
            <span>{copied ? copy.copiedSnippet : copy.copySnippet}</span>
          </Button>
        </CardHeader>
        <CardContent className="min-w-0 space-y-3">
          <p className="min-w-0 break-words text-xs leading-5 text-muted">{copy.unconfiguredSetupDesc}</p>
          <pre
            data-testid="docker-socket-proxy-snippet"
            className="w-full max-w-full overflow-x-auto rounded-md border border-line bg-panel-inset p-3 font-mono text-xs leading-5 text-ink"
          >
            {SOCKET_PROXY_SNIPPET}
          </pre>
          <p
            data-testid="docker-setup-local-note"
            className="min-w-0 break-words [overflow-wrap:anywhere] text-xs leading-5 text-muted"
          >
            {copy.unconfiguredLocalNote}
          </p>
        </CardContent>
      </Card>
    </div>
  )
}

function DockerSummaryTiles({
  summary,
  stacks,
  containers,
  copy,
}: {
  summary: DockerSummaryResponse
  stacks: DockerStack[]
  containers: DockerContainer[]
  copy: DockerCopy
}) {
  const unhealthyNames = containers
    .filter((c) => c.health_status === "unhealthy")
    .slice(0, 2)
    .map((c) => c.name)
    .join(", ")
  const exitedNames = containers
    .filter((c) => c.state === "exited" || c.state === "dead")
    .slice(0, 2)
    .map((c) => c.name)
    .join(", ")
  const driftedCount = stacks.filter((s) => Boolean(s.drift_detected)).length

  return (
    <StatGrid data-testid="docker-stat-grid">
      <StatTile
        label={copy.tileStacks}
        value={summary.stacks_total === 0 ? "—" : `${summary.stacks_healthy}/${summary.stacks_total}`}
        detail={
          summary.stacks_total === 0
            ? copy.tileStacksEmpty
            : `${summary.stacks_healthy} ${copy.tileStacksHealthy}`
        }
        tone={
          summary.stacks_total === 0
            ? "default"
            : summary.stacks_healthy < summary.stacks_total
              ? "warning"
              : "success"
        }
      />
      <StatTile
        label={copy.tileRunning}
        value={summary.containers_total === 0 ? "—" : summary.containers_running}
        detail={
          summary.containers_total === 0
            ? copy.tileContainersEmpty
            : `${copy.tileOfTotal} ${summary.containers_total}`
        }
      />
      <StatTile
        label={copy.tileUnhealthy}
        value={summary.containers_unhealthy}
        detail={unhealthyNames || copy.tileAllHealthy}
        tone={summary.containers_unhealthy > 0 ? "danger" : "default"}
      />
      <StatTile
        label={copy.tileExited}
        value={summary.containers_exited}
        detail={
          exitedNames ||
          (driftedCount > 0 ? `${driftedCount} ${copy.tileDriftSuffix}` : copy.tileNoneExited)
        }
        tone={summary.containers_exited > 0 ? "warning" : "default"}
      />
    </StatGrid>
  )
}

function stackStatusSummary(stack: DockerStack, copy: DockerCopy): string {
  if (stack.status === "degraded") {
    return stack.drift_detected
      ? `${copy.stackDegradedNote} · ${copy.stackDriftNote}`
      : copy.stackDegradedNote
  }
  if (stack.status === "stopped") return copy.stackStoppedNote
  if (stack.drift_detected) return copy.stackDriftNote
  return copy.stackHealthyNote
}

function StackCard({
  stack,
  stackContainers,
  readOnly,
  previewPending,
  copy,
  onOpenDiff,
  onViewContainers,
  onAction,
}: {
  stack: DockerStack
  stackContainers: DockerContainer[]
  readOnly: boolean
  previewPending: boolean
  copy: DockerCopy
  onOpenDiff: (project: string) => void
  onViewContainers: (project: string) => void
  onAction: (project: string, action: DockerActionType) => void
}) {
  const resolved = resolveDockerStatus(stack.status, copy)
  const canRestart = !readOnly && stack.allowed_actions.includes("restart_stack")
  const canPull = !readOnly && stack.allowed_actions.includes("pull_stack")
  const canRecreate = !readOnly && stack.allowed_actions.includes("recreate_stack")
  const configSubtitle = stack.config_files[0] || stack.working_dir || copy.composeUnavailable

  const serviceTone = (service: string): "danger" | "warning" | "neutral" => {
    const matching = stackContainers.filter((c) => c.service === service)
    if (matching.some((c) => c.health_status === "unhealthy")) return "danger"
    if (matching.some((c) => c.state !== "running")) return "warning"
    return "neutral"
  }

  return (
    <Card data-testid={`docker-stack-card-${stack.name}`} className="flex flex-col justify-between">
      <CardHeader className="space-y-2">
        <div className="flex items-start justify-between gap-2">
          <div className="min-w-0">
            <div className="flex items-center gap-1.5">
              <Layers className="h-3.5 w-3.5 shrink-0 text-accent" aria-hidden="true" />
              <h2 className="truncate font-mono text-sm font-semibold text-ink">{stack.name}</h2>
            </div>
            <p className="truncate font-mono text-[11px] text-muted" title={configSubtitle}>
              {configSubtitle}
            </p>
          </div>
          <Status value={stack.status} tone={resolved.tone} label={resolved.label} />
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          <Badge
            tone={
              stack.status === "healthy"
                ? "success"
                : stack.status === "stopped"
                  ? "neutral"
                  : "warning"
            }
            className="tabular-nums"
          >
            {stack.containers_running}/{stack.containers_total} {copy.runningUnit}
          </Badge>
          {stack.containers_unhealthy > 0 ? (
            <Badge tone="danger">
              {stack.containers_unhealthy} {copy.unhealthyBadge}
            </Badge>
          ) : null}
          {stack.drift_detected ? (
            <Badge tone="warning">{copy.driftBadge}</Badge>
          ) : (
            <Badge tone={stack.has_compose_file ? "info" : "neutral"}>
              {stack.has_compose_file ? copy.syncedBadge : copy.composeUnavailable}
            </Badge>
          )}
        </div>
      </CardHeader>
      <CardContent className="flex flex-1 flex-col justify-between gap-3 pt-3">
        <div className="space-y-2">
          <div className="flex flex-wrap gap-1.5">
            {stack.services.map((svc) => (
              <Badge key={svc} tone={serviceTone(svc)} className="font-mono">
                {svc}
              </Badge>
            ))}
          </div>
          <p className="text-xs leading-5 text-muted">{stackStatusSummary(stack, copy)}</p>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-1.5 border-t border-line/60 pt-2.5">
          <div className="flex flex-wrap items-center gap-1.5">
            <Button
              type="button"
              variant="secondary"
              size="small"
              onClick={() => onViewContainers(stack.name)}
            >
              <Box className="h-3.5 w-3.5" aria-hidden="true" />
              {copy.viewContainers}
            </Button>
            <Button
              type="button"
              variant="secondary"
              size="small"
              disabled={!stack.has_compose_file}
              title={!stack.has_compose_file ? copy.composeUnavailable : undefined}
              onClick={() => onOpenDiff(stack.name)}
            >
              <FileDiff className="h-3.5 w-3.5" aria-hidden="true" />
              {copy.inspectDiff}
            </Button>
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            <Button
              type="button"
              variant="secondary"
              size="small"
              disabled={!canRestart || previewPending}
              title={!canRestart ? copy.actionDisabledHint : undefined}
              onClick={() => onAction(stack.name, "restart_stack")}
            >
              <RotateCw className="h-3.5 w-3.5" aria-hidden="true" />
              {copy.restartStack}
            </Button>
            <Button
              type="button"
              variant="secondary"
              size="small"
              disabled={!canPull || previewPending}
              title={!canPull ? copy.actionDisabledHint : undefined}
              onClick={() => onAction(stack.name, "pull_stack")}
            >
              <Download className="h-3.5 w-3.5" aria-hidden="true" />
              {copy.pullStack}
            </Button>
            <Button
              type="button"
              variant="secondary"
              size="small"
              disabled={!canRecreate || previewPending}
              title={!canRecreate ? copy.actionDisabledHint : undefined}
              onClick={() => onAction(stack.name, "recreate_stack")}
            >
              <Layers className="h-3.5 w-3.5" aria-hidden="true" />
              {copy.recreateStack}
            </Button>
          </div>
        </div>
      </CardContent>
    </Card>
  )
}

function StacksCardsView({
  stacks,
  containers,
  readOnly,
  previewPending,
  loading,
  copy,
  onOpenDiff,
  onViewContainers,
  onAction,
}: {
  stacks: DockerStack[]
  containers: DockerContainer[]
  readOnly: boolean
  previewPending: boolean
  loading: boolean
  copy: DockerCopy
  onOpenDiff: (project: string) => void
  onViewContainers: (project: string) => void
  onAction: (project: string, action: DockerActionType) => void
}) {
  const [query, setQuery] = useState("")

  const sortedStacks = useMemo(() => sortStacksPriority(stacks), [stacks])
  const filteredStacks = useMemo(() => {
    const q = query.trim().toLowerCase()
    if (!q) return sortedStacks
    return sortedStacks.filter(
      (s) =>
        s.name.toLowerCase().includes(q) ||
        s.services.some((svc) => svc.toLowerCase().includes(q)),
    )
  }, [query, sortedStacks])

  if (loading && stacks.length === 0) {
    return <StatePanel kind="loading" title={copy.loadingTitle} />
  }

  if (stacks.length === 0) {
    return <StatePanel kind="empty" title={copy.emptyStacks} />
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2.5 rounded-lg border border-line bg-panel-inset px-3 py-2">
        <div className="flex min-w-[12rem] max-w-xs flex-1 items-center gap-1.5 rounded-md border border-line bg-panel px-2.5 py-1">
          <Search className="h-3.5 w-3.5 shrink-0 text-muted" aria-hidden="true" />
          <input
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder={copy.searchStacks}
            aria-label={copy.searchStacks}
            className="w-full bg-transparent text-xs text-ink placeholder:text-muted focus:outline-none"
          />
          {query ? (
            <button
              type="button"
              onClick={() => setQuery("")}
              aria-label={copy.close}
              className="text-muted hover:text-ink"
            >
              <X className="h-3 w-3" aria-hidden="true" />
            </button>
          ) : null}
        </div>
        <span className="shrink-0 text-xs font-medium text-muted tabular-nums">
          {filteredStacks.length === stacks.length
            ? String(stacks.length)
            : `${filteredStacks.length} / ${stacks.length}`}
        </span>
      </div>

      {filteredStacks.length === 0 ? (
        <StatePanel kind="empty" title={copy.emptyStacks} />
      ) : (
        <div
          data-testid="docker-stacks-grid"
          className="grid gap-3 md:grid-cols-2 xl:grid-cols-3"
        >
          {filteredStacks.map((stack) => (
            <StackCard
              key={stack.name}
              stack={stack}
              stackContainers={containers.filter((c) => c.project === stack.name)}
              readOnly={readOnly}
              previewPending={previewPending}
              copy={copy}
              onOpenDiff={onOpenDiff}
              onViewContainers={onViewContainers}
              onAction={onAction}
            />
          ))}
        </div>
      )}
    </div>
  )
}

export function DockerComposePage(_props: PluginPageProps) {
  const { locale } = useLocale()
  const copy = getDockerCopy(locale)

  const [tab, setTab] = useState<MainTab>("stacks")
  const [selectedProject, setSelectedProject] = useState("")
  const [summary, setSummary] = useState<DockerSummaryResponse | null>(null)
  const [stacks, setStacks] = useState<DockerStack[]>([])
  const [containers, setContainers] = useState<DockerContainer[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  const [inspectTarget, setInspectTarget] = useState<{
    container: DockerContainer
    tab: ContainerSheetTab
  } | null>(null)

  const [diffProject, setDiffProject] = useState<string | null>(null)
  const [diffData, setDiffData] = useState<DockerStackDiffResponse | null>(null)
  const [diffLoading, setDiffLoading] = useState(false)
  const [diffError, setDiffError] = useState<string | null>(null)
  const diffReqRef = useRef(0)

  const [previewPending, setPreviewPending] = useState(false)
  const [pendingPreview, setPendingPreview] = useState<DockerActionPreviewResponse | null>(null)
  const [executePending, setExecutePending] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)

  const loadAll = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const sumRes = await apiFetch<DockerSummaryResponse>("/plugins/docker_compose/summary")
      setSummary(sumRes)
      if (sumRes.configured) {
        const [stacksRes, containersRes] = await Promise.all([
          apiFetch<DockerStacksResponse>("/plugins/docker_compose/stacks"),
          apiFetch<DockerContainersResponse>("/plugins/docker_compose/containers"),
        ])
        setStacks(stacksRes.stacks)
        setContainers(containersRes.containers)
      } else {
        setStacks([])
        setContainers([])
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : copy.errorFallback)
    } finally {
      setLoading(false)
    }
  }, [copy.errorFallback])

  useEffect(() => {
    void loadAll()
  }, [loadAll])

  const openStackDiff = useCallback(
    async (project: string) => {
      const reqId = ++diffReqRef.current
      setDiffProject(project)
      setDiffData(null)
      setDiffLoading(true)
      setDiffError(null)
      try {
        const res = await apiFetch<DockerStackDiffResponse>(
          `/plugins/docker_compose/stacks/${encodeURIComponent(project)}/diff`,
        )
        if (reqId !== diffReqRef.current) return
        setDiffData(res)
      } catch (err) {
        if (reqId !== diffReqRef.current) return
        setDiffError(err instanceof Error ? err.message : copy.diffError)
      } finally {
        if (reqId === diffReqRef.current) {
          setDiffLoading(false)
        }
      }
    },
    [copy.diffError],
  )

  const closeStackDiff = useCallback(() => {
    diffReqRef.current += 1
    setDiffProject(null)
    setDiffData(null)
    setDiffError(null)
    setDiffLoading(false)
  }, [])

  const triggerPreview = useCallback(
    async (targetType: DockerTargetType, target: string, action: DockerActionType) => {
      setPreviewPending(true)
      setError(null)
      setActionError(null)
      try {
        const preview = await apiFetch<DockerActionPreviewResponse>(
          "/plugins/docker_compose/actions/preview",
          {
            method: "POST",
            body: { target_type: targetType, target, action },
          },
        )
        setPendingPreview(preview)
      } catch (err) {
        const msg = err instanceof Error ? err.message : copy.previewFailed
        setError(`${copy.previewFailed}: ${msg}`)
      } finally {
        setPreviewPending(false)
      }
    },
    [copy.previewFailed],
  )

  const handleConfirm = useCallback(async () => {
    if (!pendingPreview) return
    setExecutePending(true)
    setActionError(null)
    try {
      const res = await apiFetch<DockerActionExecuteResponse>(
        "/plugins/docker_compose/actions/execute",
        {
          method: "POST",
          body: { token: pendingPreview.token },
        },
      )
      if (res.status !== "succeeded") {
        setActionError(`${res.message || res.status} (${copy.auditRecorded}: ${res.audit_id})`)
        return
      }
      setPendingPreview(null)
      setActionError(null)
      setNotice(`${res.message} (${copy.auditRecorded}: ${res.audit_id})`)
      await loadAll()
    } catch (err) {
      setActionError(err instanceof Error ? err.message : copy.errorFallback)
    } finally {
      setExecutePending(false)
    }
  }, [copy.auditRecorded, copy.errorFallback, loadAll, pendingPreview])

  const filteredContainers = useMemo(
    () =>
      selectedProject
        ? containers.filter((c) => c.project === selectedProject)
        : containers,
    [containers, selectedProject],
  )

  const containerColumns = useMemo<DataTableColumn<DockerContainer>[]>(
    () => [
      {
        id: "name",
        header: copy.colContainer,
        minWidth: "11rem",
        truncate: true,
        accessor: (row) => `${row.name} ${row.short_id}`,
        cell: (row) => (
          <div className="min-w-0">
            <div className="truncate font-medium text-ink">{row.name}</div>
            <div className="font-mono text-[11px] text-muted">{row.short_id}</div>
          </div>
        ),
      },
      {
        id: "project",
        header: copy.colProjectService,
        minWidth: "9rem",
        hideBelow: "md",
        accessor: (row) => (row.project ? `${row.project}/${row.service}` : copy.standalone),
        cell: (row) =>
          row.project ? (
            <span className="font-mono text-xs text-muted">
              {row.project} / {row.service || "—"}
            </span>
          ) : (
            <span className="text-xs text-muted">{copy.standalone}</span>
          ),
      },
      {
        id: "image",
        header: copy.colImage,
        minWidth: "11rem",
        truncate: true,
        hideBelow: "lg",
        accessor: (row) => row.image,
        cell: (row) => <span className="font-mono text-xs text-muted">{row.image}</span>,
      },
      {
        id: "state",
        header: copy.colState,
        minWidth: "8.5rem",
        nowrap: true,
        accessor: (row) => `${row.state} ${row.health_status}`,
        cell: (row) => {
          const st = resolveContainerDisplayStatus(row, copy)
          return <Status value={st.value} tone={st.tone} label={st.label} />
        },
      },
      {
        id: "ports",
        header: copy.colPorts,
        width: "10rem",
        truncate: true,
        nowrap: true,
        hideBelow: "md",
        accessor: (row) => row.ports.join(", "),
        cell: (row) =>
          row.ports.length > 0 ? (
            <span className="font-mono text-xs text-muted tabular-nums">
              {row.ports.join(", ")}
            </span>
          ) : (
            <span className="text-xs text-muted">—</span>
          ),
      },
      {
        id: "resources",
        header: copy.colResources,
        width: "9.5rem",
        numeric: true,
        nowrap: true,
        hideBelow: "xl",
        accessor: (row) => formatContainerResources(row),
        cell: (row) => (
          <span className="font-mono text-xs text-muted tabular-nums">
            {formatContainerResources(row)}
          </span>
        ),
      },
      {
        id: "actions",
        header: copy.colActions,
        width: "7rem",
        align: "right",
        nowrap: true,
        sticky: "right",
        cell: (row) => {
          const canStart = row.allowed_actions.includes("start")
          const canStop = row.allowed_actions.includes("stop")
          const canRestart = row.allowed_actions.includes("restart")

          const inline: RowActionItem[] = [
            {
              id: "logs",
              label: copy.inspectLogs,
              icon: <ScrollText className="h-3.5 w-3.5" aria-hidden="true" />,
              onClick: () => setInspectTarget({ container: row, tab: "logs" }),
            },
          ]
          if (row.exec_allowed) {
            inline.push({
              id: "exec",
              label: copy.inspectExec,
              icon: <Terminal className="h-3.5 w-3.5" aria-hidden="true" />,
              onClick: () => setInspectTarget({ container: row, tab: "exec" }),
            })
          }

          const menu: RowActionMenuEntry[] = [
            {
              id: "overview",
              label: copy.inspectOverview,
              icon: <Box className="h-3.5 w-3.5" aria-hidden="true" />,
              onClick: () => setInspectTarget({ container: row, tab: "overview" }),
            },
            "separator",
            {
              id: "start",
              label: copy.actionStart,
              icon: <Play className="h-3.5 w-3.5" aria-hidden="true" />,
              disabled: !canStart || previewPending,
              title: !canStart ? copy.actionDisabledHint : undefined,
              onClick: () => void triggerPreview("container", row.name, "start"),
            },
            {
              id: "restart",
              label: copy.actionRestart,
              icon: <RotateCw className="h-3.5 w-3.5" aria-hidden="true" />,
              disabled: !canRestart || previewPending,
              title: !canRestart ? copy.actionDisabledHint : undefined,
              onClick: () => void triggerPreview("container", row.name, "restart"),
            },
            {
              id: "stop",
              label: copy.actionStop,
              icon: <Square className="h-3.5 w-3.5" aria-hidden="true" />,
              tone: "danger",
              disabled: !canStop || previewPending,
              title: !canStop ? copy.actionDisabledHint : undefined,
              onClick: () => void triggerPreview("container", row.name, "stop"),
            },
          ]
          return <RowActions inline={inline} menu={menu} />
        },
      },
    ],
    [copy, previewPending, triggerPreview],
  )

  if (loading && !summary) {
    return <StatePanel kind="loading" title={copy.loadingTitle} />
  }

  if (error && !summary) {
    return <StatePanel kind="error" title={copy.errorTitle} description={error} onRetry={loadAll} />
  }

  if (summary && !summary.configured) {
    return (
      <UnconfiguredDockerView
        copy={copy}
        loading={loading}
        onRefresh={() => void loadAll()}
      />
    )
  }

  const localizedActionLabel = pendingPreview
    ? formatActionLabel(pendingPreview.action_id, pendingPreview.target_type, copy)
    : ""

  const confirmRequest: ConfirmActionRequest | null = pendingPreview
    ? {
        title: `${copy.confirmTitle}: ${localizedActionLabel}`,
        description: formatConfirmDescription(pendingPreview, locale, localizedActionLabel),
        risk: pendingPreview.risk,
        targetLabel: copy.confirmTarget,
        targetValue: pendingPreview.target,
        confirmButtonLabel: copy.confirmBtn,
        cancelButtonLabel: copy.cancelBtn,
        warningBanner:
          pendingPreview.warnings.length > 0 ? pendingPreview.warnings.join(" · ") : undefined,
        details: [
          { label: copy.detailAction, value: localizedActionLabel },
          { label: copy.detailExpires, value: pendingPreview.expires_at },
        ],
      }
    : null

  return (
    <div className="space-y-4">
      <PageHeader
        title={copy.title}
        meta={
          summary ? (
            <div
              className="flex flex-wrap items-center gap-2 text-xs tabular-nums"
              data-testid="docker-header-meta"
            >
              <span className="text-muted">
                {summary.stacks_healthy}/{summary.stacks_total} {copy.metaStacks}
              </span>
              <span className="text-muted/50" aria-hidden="true">
                ·
              </span>
              <span className="text-muted">
                {summary.containers_running}/{summary.containers_total} {copy.metaRunning}
              </span>
              {summary.containers_unhealthy > 0 ? (
                <Badge tone="danger">
                  {summary.containers_unhealthy} {copy.unhealthyBadge}
                </Badge>
              ) : null}
              {summary.containers_exited > 0 ? (
                <Badge tone="warning">
                  {summary.containers_exited} {copy.exitedBadge}
                </Badge>
              ) : null}
              {summary.read_only ? <Badge tone="warning">{copy.readOnlyBadge}</Badge> : null}
            </div>
          ) : null
        }
        actions={
          <RefreshActionButton
            loading={loading}
            label={copy.refreshList}
            onRefresh={() => void loadAll()}
          />
        }
      />

      {notice ? (
        <div
          role="status"
          data-testid="docker-action-notice"
          className="flex items-center justify-between gap-3 rounded-lg border border-success/25 bg-success-soft px-3.5 py-2 text-xs text-success-ink"
        >
          <span>{notice}</span>
          <button type="button" onClick={() => setNotice(null)} className="font-medium hover:underline">
            {copy.close}
          </button>
        </div>
      ) : null}

      {error ? (
        <div
          role="alert"
          className="rounded-lg border border-danger/25 bg-danger-soft px-3.5 py-2.5 text-xs text-danger-ink"
        >
          {error}
        </div>
      ) : null}

      {summary ? (
        <DockerSummaryTiles
          summary={summary}
          stacks={stacks}
          containers={containers}
          copy={copy}
        />
      ) : null}

      <div className="flex items-center gap-1 border-b border-line" role="tablist">
        <button
          type="button"
          role="tab"
          aria-selected={tab === "stacks"}
          onClick={() => setTab("stacks")}
          className={`-mb-px inline-flex items-center gap-1.5 whitespace-nowrap border-b-2 px-3 py-2 text-xs font-medium transition-colors ${
            tab === "stacks" ? "border-accent text-ink" : "border-transparent text-muted hover:text-ink"
          }`}
        >
          <Layers className="h-3.5 w-3.5" aria-hidden="true" />
          <span>{copy.tabStacks}</span>
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === "containers"}
          onClick={() => setTab("containers")}
          className={`-mb-px inline-flex items-center gap-1.5 whitespace-nowrap border-b-2 px-3 py-2 text-xs font-medium transition-colors ${
            tab === "containers"
              ? "border-accent text-ink"
              : "border-transparent text-muted hover:text-ink"
          }`}
        >
          <Box className="h-3.5 w-3.5" aria-hidden="true" />
          <span>{copy.tabContainers}</span>
        </button>
      </div>

      {tab === "stacks" ? (
        <StacksCardsView
          stacks={stacks}
          containers={containers}
          readOnly={summary?.read_only ?? true}
          previewPending={previewPending}
          loading={loading}
          copy={copy}
          onOpenDiff={(project) => void openStackDiff(project)}
          onViewContainers={(project) => {
            setSelectedProject(project)
            setTab("containers")
          }}
          onAction={(project, action) => void triggerPreview("stack", project, action)}
        />
      ) : (
        <DataTable
          columns={containerColumns}
          rows={filteredContainers}
          rowKey={(row) => row.id}
          density="compact"
          searchable
          searchPlaceholder={copy.searchContainers}
          toolbar={
            <select
              aria-label={copy.allProjects}
              value={selectedProject}
              onChange={(e) => setSelectedProject(e.target.value)}
              className="rounded border border-line bg-panel px-2.5 py-1.5 text-xs text-ink"
            >
              <option value="">{copy.allProjects}</option>
              {stacks.map((s) => (
                <option key={s.name} value={s.name}>
                  {s.name}
                </option>
              ))}
            </select>
          }
          loading={loading}
          emptyTitle={copy.emptyContainers}
          initialSortColumnId="name"
          onRowClick={(row) => setInspectTarget({ container: row, tab: "overview" })}
          data-testid="docker-containers-table"
        />
      )}

      <ContainerInspectSheet
        container={inspectTarget?.container ?? null}
        tab={inspectTarget?.tab ?? "overview"}
        onTabChange={(nextTab) =>
          setInspectTarget((prev) => (prev ? { ...prev, tab: nextTab } : null))
        }
        onClose={() => setInspectTarget(null)}
      />

      <StackDiffSheet
        project={diffProject}
        diff={diffData}
        loading={diffLoading}
        error={diffError}
        onRetry={() => (diffProject ? openStackDiff(diffProject) : Promise.resolve())}
        onClose={closeStackDiff}
      />

      <ConfirmActionDialog
        open={pendingPreview !== null}
        request={confirmRequest}
        pending={executePending}
        error={actionError}
        onConfirm={() => void handleConfirm()}
        onCancel={() => {
          if (!executePending) {
            setPendingPreview(null)
            setActionError(null)
          }
        }}
      />
    </div>
  )
}
