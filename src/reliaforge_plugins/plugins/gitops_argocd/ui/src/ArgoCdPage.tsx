import {
  Badge,
  Button,
  ConfirmActionDialog,
  DataTable,
  PageHeader,
  PluginLink,
  RowActions,
  Sheet,
  StatePanel,
  Status,
  apiFetch,
  useLocale,
  type ConfirmActionRequest,
  type DataTableColumn,
  type PluginPageProps,
  type RowActionItem,
  type RowActionMenuEntry,
  type StatusTone,
} from "@reliaforge/plugin-sdk"
import {
  ArrowUpRight,
  CornerDownRight,
  ExternalLink,
  FileDiff,
  GitBranch,
  History,
  Layers,
  Play,
  RefreshCw,
  RotateCw,
} from "lucide-react"
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { useInRouterContext, useSearchParams } from "react-router-dom"
import { DiffViewerPanel } from "./DiffViewerPanel"
import { PreSyncReviewSheet } from "./PreSyncReviewSheet"
import { SyncHistoryPanel } from "./SyncHistoryPanel"
import { getArgocdCopy } from "./i18n"
import type {
  ActionExecuteResponse,
  ActionPreviewResponse,
  ArgoAction,
  ArgoApplication,
  ArgoApplicationDetailResponse,
  ArgoApplicationDiffResponse,
  ArgoApplicationsResponse,
  ArgoResource,
} from "./types"
import {
  appAttentionRank,
  buildCommitUrl,
  buildK8sJumpTarget,
  isNeutralResourceHealth,
  shortRevision,
} from "./utils"

type DetailTab = "resources" | "diff" | "history"
type AppFilter = "all" | "attention" | "out_of_sync"

function AppDeepLinkBridge({
  configured,
  onOpenApp,
  clearSignal,
}: {
  configured: boolean
  onOpenApp: (name: string) => void
  clearSignal: number
}) {
  const [searchParams, setSearchParams] = useSearchParams()
  const appParam = searchParams.get("app")?.trim() ?? ""
  const lastOpenedRef = useRef("")
  const prevClearSignalRef = useRef(clearSignal)

  useEffect(() => {
    if (!configured) return
    if (appParam && appParam !== lastOpenedRef.current) {
      lastOpenedRef.current = appParam
      onOpenApp(appParam)
    } else if (!appParam) {
      lastOpenedRef.current = ""
    }
  }, [appParam, configured, onOpenApp])

  useEffect(() => {
    if (clearSignal === prevClearSignalRef.current) return
    prevClearSignalRef.current = clearSignal
    if (searchParams.has("app")) {
      const next = new URLSearchParams(searchParams)
      next.delete("app")
      setSearchParams(next, { replace: true })
    }
  }, [clearSignal, searchParams, setSearchParams])

  return null
}

function resolveHealthStatus(
  status: string,
  copy: ReturnType<typeof getArgocdCopy>,
): { tone?: StatusTone; label?: string } {
  const norm = status.trim().toLowerCase()
  if (norm === "missing") return { tone: "danger", label: copy.healthMissing }
  if (norm === "suspended") return { tone: "neutral", label: copy.healthSuspended }
  return {}
}

interface PendingDialogState {
  appName: string
  action: ArgoAction
  revisionId?: number
  preview: ActionPreviewResponse
}

export function ArgoCdPage(_props: PluginPageProps) {
  const { locale } = useLocale()
  const copy = getArgocdCopy(locale)
  const inRouter = useInRouterContext()

  const [data, setData] = useState<ArgoApplicationsResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [appFilter, setAppFilter] = useState<AppFilter>("all")
  const [deepLinkClearSignal, setDeepLinkClearSignal] = useState(0)

  const [selectedAppName, setSelectedAppName] = useState<string | null>(null)
  const [detailTab, setDetailTab] = useState<DetailTab>("resources")
  const [appDetail, setAppDetail] = useState<ArgoApplicationDetailResponse | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState<string | null>(null)

  const [detailDiff, setDetailDiff] = useState<ArgoApplicationDiffResponse | null>(null)
  const [detailDiffLoading, setDetailDiffLoading] = useState(false)
  const [detailDiffError, setDetailDiffError] = useState<string | null>(null)

  const [preSyncAppName, setPreSyncAppName] = useState<string | null>(null)
  const [preSyncDiff, setPreSyncDiff] = useState<ArgoApplicationDiffResponse | null>(null)
  const [preSyncDiffLoading, setPreSyncDiffLoading] = useState(false)
  const [preSyncDiffError, setPreSyncDiffError] = useState<string | null>(null)

  const [previewPending, setPreviewPending] = useState(false)
  const [dialogState, setDialogState] = useState<PendingDialogState | null>(null)
  const [executePending, setExecutePending] = useState(false)
  const [executeError, setExecuteError] = useState<string | null>(null)
  const detailRequestIdRef = useRef(0)
  const detailDiffRequestIdRef = useRef(0)
  const preSyncRequestIdRef = useRef(0)

  const closeDetail = useCallback(() => {
    detailRequestIdRef.current += 1
    detailDiffRequestIdRef.current += 1
    setSelectedAppName(null)
    setDetailTab("resources")
    setAppDetail(null)
    setDetailError(null)
    setDetailLoading(false)
    setDetailDiff(null)
    setDetailDiffError(null)
    setDetailDiffLoading(false)
    setDeepLinkClearSignal((prev) => prev + 1)
  }, [])

  const closePreSyncReview = useCallback(() => {
    preSyncRequestIdRef.current += 1
    setPreSyncAppName(null)
    setPreSyncDiff(null)
    setPreSyncDiffError(null)
    setPreSyncDiffLoading(false)
  }, [])

  const loadApplications = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const payload = await apiFetch<ArgoApplicationsResponse>("/plugins/gitops_argocd/applications")
      setData(payload)
    } catch (err) {
      setError(err instanceof Error ? err.message : copy.errorFallback)
    } finally {
      setLoading(false)
    }
  }, [copy.errorFallback])

  const loadDetailDiff = useCallback(
    async (name: string) => {
      const reqId = ++detailDiffRequestIdRef.current
      setDetailDiffLoading(true)
      setDetailDiffError(null)
      try {
        const payload = await apiFetch<ArgoApplicationDiffResponse>(
          `/plugins/gitops_argocd/applications/${encodeURIComponent(name)}/diff`,
        )
        if (reqId !== detailDiffRequestIdRef.current || payload.name !== name) return
        setDetailDiff(payload)
      } catch (err) {
        if (reqId !== detailDiffRequestIdRef.current) return
        setDetailDiffError(err instanceof Error ? err.message : copy.diffError)
      } finally {
        if (reqId === detailDiffRequestIdRef.current) {
          setDetailDiffLoading(false)
        }
      }
    },
    [copy.diffError],
  )

  const loadDetail = useCallback(
    async (name: string, options?: { resetTab?: boolean }) => {
      const resetTab = options?.resetTab ?? true
      const reqId = ++detailRequestIdRef.current
      setSelectedAppName(name)
      if (resetTab) {
        detailDiffRequestIdRef.current += 1
        setDetailTab("resources")
        setAppDetail(null)
        setDetailDiff(null)
        setDetailDiffError(null)
        setDetailDiffLoading(false)
      }
      setDetailLoading(true)
      setDetailError(null)
      try {
        const payload = await apiFetch<ArgoApplicationDetailResponse>(
          `/plugins/gitops_argocd/applications/${encodeURIComponent(name)}`,
        )
        if (reqId !== detailRequestIdRef.current || payload.name !== name) return
        setAppDetail(payload)
      } catch (err) {
        if (reqId !== detailRequestIdRef.current) return
        setDetailError(err instanceof Error ? err.message : copy.treeError)
      } finally {
        if (reqId === detailRequestIdRef.current) {
          setDetailLoading(false)
        }
      }
    },
    [copy.treeError],
  )

  const handleSelectTab = useCallback(
    (tab: DetailTab) => {
      setDetailTab(tab)
      if (tab === "diff" && selectedAppName && !detailDiff && !detailDiffLoading) {
        void loadDetailDiff(selectedAppName)
      }
    },
    [detailDiff, detailDiffLoading, loadDetailDiff, selectedAppName],
  )

  const handleRefreshDetail = useCallback(async () => {
    if (!selectedAppName) return
    await loadDetail(selectedAppName, { resetTab: false })
    if (detailTab === "diff") {
      await loadDetailDiff(selectedAppName)
    }
  }, [detailTab, loadDetail, loadDetailDiff, selectedAppName])

  const loadPreSyncDiff = useCallback(
    async (name: string) => {
      const reqId = ++preSyncRequestIdRef.current
      setPreSyncDiffLoading(true)
      setPreSyncDiffError(null)
      try {
        const payload = await apiFetch<ArgoApplicationDiffResponse>(
          `/plugins/gitops_argocd/applications/${encodeURIComponent(name)}/diff`,
        )
        if (reqId !== preSyncRequestIdRef.current || payload.name !== name) return
        setPreSyncDiff(payload)
      } catch (err) {
        if (reqId !== preSyncRequestIdRef.current) return
        setPreSyncDiffError(err instanceof Error ? err.message : copy.diffError)
      } finally {
        if (reqId === preSyncRequestIdRef.current) {
          setPreSyncDiffLoading(false)
        }
      }
    },
    [copy.diffError],
  )

  const openPreSyncReview = useCallback(
    async (appName: string) => {
      setPreSyncAppName(appName)
      setPreSyncDiff(null)
      await loadPreSyncDiff(appName)
    },
    [loadPreSyncDiff],
  )

  useEffect(() => {
    void loadApplications()
  }, [loadApplications])

  const triggerPreview = useCallback(
    async (appName: string, action: ArgoAction, revisionId?: number) => {
      setPreviewPending(true)
      setExecuteError(null)
      setError(null)
      try {
        const body =
          revisionId !== undefined ? { action, revision_id: revisionId } : { action }
        const preview = await apiFetch<ActionPreviewResponse>(
          `/plugins/gitops_argocd/applications/${encodeURIComponent(appName)}/actions/preview`,
          { method: "POST", body },
        )
        setDialogState({ appName, action, revisionId, preview })
      } catch (err) {
        const msg = err instanceof Error ? err.message : copy.previewFailed
        setError(`${copy.previewFailed}: ${msg}`)
      } finally {
        setPreviewPending(false)
      }
    },
    [copy.previewFailed],
  )

  const handleProceedPreSync = useCallback(async () => {
    if (!preSyncAppName) return
    const target = preSyncAppName
    closePreSyncReview()
    await triggerPreview(target, "sync")
  }, [closePreSyncReview, preSyncAppName, triggerPreview])

  const handleConfirm = useCallback(async () => {
    if (!dialogState) return
    setExecutePending(true)
    setExecuteError(null)
    try {
      const result = await apiFetch<ActionExecuteResponse>(
        `/plugins/gitops_argocd/applications/${encodeURIComponent(dialogState.appName)}/actions/execute`,
        { method: "POST", body: { token: dialogState.preview.token } },
      )
      if (result.status !== "succeeded") {
        setDialogState(null)
        setExecuteError(null)
        setError(`${result.message || result.status} (${copy.auditRecorded}: ${result.audit_id})`)
        return
      }
      const targetName = dialogState.appName
      setDialogState(null)
      setNotice(`${result.message} (${copy.auditRecorded}: ${result.audit_id})`)
      await loadApplications()
      if (selectedAppName === targetName) {
        await loadDetail(targetName, { resetTab: false })
        if (detailTab === "diff") {
          await loadDetailDiff(targetName)
        }
      }
    } catch (err) {
      setDialogState(null)
      setExecuteError(null)
      setError(err instanceof Error ? err.message : "Action execution failed")
    } finally {
      setExecutePending(false)
    }
  }, [copy.auditRecorded, detailTab, dialogState, loadApplications, loadDetail, loadDetailDiff, selectedAppName])

  const actionLabel = useCallback(
    (action: ArgoAction) => {
      if (action === "hard_refresh") return copy.actionHardRefresh
      if (action === "sync") return copy.actionSync
      if (action === "rollback") return copy.actionRollback
      return copy.actionRefresh
    },
    [copy.actionHardRefresh, copy.actionRefresh, copy.actionRollback, copy.actionSync],
  )

  const columns = useMemo<DataTableColumn<ArgoApplication>[]>(
    () => [
      {
        id: "name",
        header: copy.colName,
        className: "min-w-[7rem] sm:min-w-[10rem]",
        truncate: true,
        accessor: (row) => row.name,
        cell: (row) => (
          <div className="flex min-w-0 items-center gap-1.5">
            <GitBranch className="h-3.5 w-3.5 shrink-0 text-accent" aria-hidden="true" />
            <span className="truncate font-medium text-ink">{row.name}</span>
          </div>
        ),
      },
      {
        id: "project",
        header: copy.colProject,
        minWidth: "9rem",
        truncate: true,
        hideBelow: "md",
        accessor: (row) => `${row.project} / ${row.namespace}`,
        cell: (row) => (
          <span className="font-mono text-xs text-muted">
            {row.project} / {row.namespace || "—"}
          </span>
        ),
      },
      {
        id: "sync_status",
        header: (
          <>
            <span className="sm:hidden">{copy.colStatusMobile}</span>
            <span className="hidden sm:inline">{copy.colSync}</span>
          </>
        ),
        className: "sm:w-32",
        nowrap: true,
        accessor: (row) => `${row.sync_status} ${row.health_status}`,
        cell: (row) => {
          const resolvedHealth = resolveHealthStatus(row.health_status, copy)
          return (
            <div className="flex flex-col gap-1 sm:block">
              <div className="inline-flex items-center gap-1.5 whitespace-nowrap">
                <Status value={row.sync_status} />
                {row.out_of_sync_count > 0 ? (
                  <span className="text-[11px] font-medium text-warning-ink tabular-nums">
                    ({row.out_of_sync_count})
                  </span>
                ) : null}
              </div>
              <div className="sm:hidden" data-testid={`argocd-mobile-health-${row.name}`}>
                <Status
                  value={row.health_status}
                  tone={resolvedHealth.tone}
                  label={resolvedHealth.label}
                />
              </div>
            </div>
          )
        },
      },
      {
        id: "health_status",
        header: copy.colHealth,
        width: "6.5rem",
        nowrap: true,
        hideBelow: "sm",
        accessor: (row) => row.health_status,
        cell: (row) => {
          const resolved = resolveHealthStatus(row.health_status, copy)
          return <Status value={row.health_status} tone={resolved.tone} label={resolved.label} />
        },
      },
      {
        id: "revision",
        header: copy.colRevision,
        width: "6.5rem",
        nowrap: true,
        hideBelow: "lg",
        accessor: (row) => row.revision,
        cell: (row) => {
          const shortSha = shortRevision(row.revision)
          const commitUrl = buildCommitUrl(row.repo_url, row.revision)
          if (commitUrl) {
            return (
              <a
                href={commitUrl}
                target="_blank"
                rel="noopener noreferrer"
                title={copy.openCommitTooltip}
                onClick={(e) => e.stopPropagation()}
                data-testid={`argocd-row-commit-link-${row.name}`}
                className="inline-flex items-center gap-1 rounded border border-line bg-panel-inset px-1.5 py-0.5 font-mono text-xs text-accent tabular-nums transition-colors hover:border-accent/40 hover:underline"
              >
                <span>{shortSha}</span>
                <ExternalLink className="h-2.5 w-2.5 shrink-0" aria-hidden="true" />
              </a>
            )
          }
          return (
            <span className="inline-block rounded border border-line bg-panel-inset px-1.5 py-0.5 font-mono text-xs text-ink tabular-nums">
              {shortSha}
            </span>
          )
        },
      },
      {
        id: "policy",
        header: copy.colPolicy,
        width: "8.5rem",
        nowrap: true,
        hideBelow: "xl",
        accessor: (row) => `${row.self_heal}-${row.prune}`,
        cell: (row) => (
          <div className="inline-flex items-center gap-1.5 whitespace-nowrap">
            {row.self_heal ? <Badge tone="neutral">{copy.selfHeal}</Badge> : null}
            {row.prune ? <Badge tone="neutral">{copy.prune}</Badge> : null}
            {!row.self_heal && !row.prune ? <span className="text-xs text-muted">—</span> : null}
          </div>
        ),
      },
      {
        id: "actions",
        header: copy.colActions,
        width: "6rem",
        align: "right",
        nowrap: true,
        sticky: "right",
        cell: (row) => {
          const canRefresh = row.allowed_actions.includes("refresh")
          const canHardRefresh = row.allowed_actions.includes("hard_refresh")
          const canSync = row.allowed_actions.includes("sync")
          const showInlineSync = row.sync_status === "OutOfSync" && canSync

          const inline: RowActionItem[] = [
            {
              id: "tree",
              label: copy.inspectTree,
              icon: <Layers className="h-3.5 w-3.5" aria-hidden="true" />,
              onClick: () => void loadDetail(row.name),
            },
          ]
          if (showInlineSync) {
            inline.push({
              id: "sync",
              label: copy.actionSync,
              icon: <Play className="h-3.5 w-3.5" aria-hidden="true" />,
              disabled: previewPending,
              onClick: () => void openPreSyncReview(row.name),
            })
          }

          const menu: RowActionMenuEntry[] = [
            {
              id: "refresh",
              label: copy.actionRefresh,
              icon: <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />,
              disabled: !canRefresh || previewPending,
              title: !canRefresh ? copy.actionDisabledHint : undefined,
              onClick: () => void triggerPreview(row.name, "refresh"),
            },
            {
              id: "hard_refresh",
              label: copy.actionHardRefresh,
              icon: <RotateCw className="h-3.5 w-3.5" aria-hidden="true" />,
              disabled: !canHardRefresh || previewPending,
              title: !canHardRefresh ? copy.actionDisabledHint : undefined,
              onClick: () => void triggerPreview(row.name, "hard_refresh"),
            },
          ]

          if (!showInlineSync) {
            menu.push({
              id: "sync",
              label: copy.actionSync,
              icon: <Play className="h-3.5 w-3.5" aria-hidden="true" />,
              disabled: !canSync || previewPending,
              title: !canSync ? copy.actionDisabledHint : undefined,
              onClick: () => void openPreSyncReview(row.name),
            })
          }

          if (row.web_url) {
            menu.push("separator", {
              id: "open",
              label: copy.openExternalApp,
              icon: <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />,
              onClick: () => window.open(row.web_url, "_blank", "noopener,noreferrer"),
            })
          }

          return <RowActions inline={inline} menu={menu} />
        },
      },
    ],
    [copy, loadDetail, openPreSyncReview, previewPending, triggerPreview],
  )

  const resourceColumns = useMemo<DataTableColumn<ArgoResource>[]>(
    () => [
      {
        id: "kind",
        header: copy.resKind,
        nowrap: true,
        accessor: (row) => row.kind,
        cell: (row) => {
          const depth = Math.max(0, Math.min(row.depth ?? 0, 5))
          return (
            <div
              className="inline-flex items-center gap-1.5 whitespace-nowrap"
              style={depth > 0 ? { paddingLeft: `${depth * 16}px` } : undefined}
              data-depth={depth}
            >
              {depth > 0 ? (
                <CornerDownRight className="h-3 w-3 shrink-0 text-muted/70" aria-hidden="true" />
              ) : null}
              <span className="font-mono text-xs font-medium text-ink">{row.kind}</span>
            </div>
          )
        },
      },
      {
        id: "namespace",
        header: copy.resNamespace,
        width: "8rem",
        nowrap: true,
        hideBelow: "sm",
        accessor: (row) => row.namespace,
        cell: (row) => (
          <span className="font-mono text-xs text-muted">
            {row.namespace || copy.clusterScope}
          </span>
        ),
      },
      {
        id: "name",
        header: copy.resName,
        minWidth: "11rem",
        accessor: (row) => `${row.name} ${row.health_message ?? ""}`.trim(),
        cell: (row) => {
          const message = row.health_message?.trim()
          const healthNorm = (row.health ?? "").trim().toLowerCase()
          const messageToneClass =
            healthNorm === "degraded" || healthNorm === "missing"
              ? "text-danger-ink"
              : "text-warning-ink"
          return (
            <div className="min-w-0 max-w-[24rem]">
              <span className="block truncate font-mono text-xs text-ink" title={row.name}>
                {row.name}
              </span>
              {message ? (
                <p
                  className={`mt-0.5 break-words text-[11px] leading-snug ${messageToneClass}`}
                  data-testid="argocd-res-health-message"
                >
                  {message}
                </p>
              ) : null}
            </div>
          )
        },
      },
      {
        id: "status",
        header: copy.resSync,
        width: "6.5rem",
        nowrap: true,
        accessor: (row) => row.status,
        cell: (row) =>
          row.status?.trim() ? (
            <Status value={row.status} />
          ) : (
            <span className="text-xs text-muted">—</span>
          ),
      },
      {
        id: "health",
        header: copy.resHealth,
        width: "6.5rem",
        nowrap: true,
        accessor: (row) => row.health,
        cell: (row) => {
          if (isNeutralResourceHealth(row)) {
            return <span className="text-xs text-muted">—</span>
          }
          const resolved = resolveHealthStatus(row.health, copy)
          return <Status value={row.health} tone={resolved.tone} label={resolved.label} />
        },
      },
      {
        id: "k8s_jump",
        header: copy.resInspect,
        width: "5rem",
        align: "right",
        nowrap: true,
        cell: (row) => {
          const target = buildK8sJumpTarget(row)
          if (!target) return null
          return (
            <PluginLink
              pluginId="kubernetes"
              to={target}
              onClick={(e) => e.stopPropagation()}
              title={copy.jumpToK8s}
              data-testid={`argocd-k8s-jump-${row.kind}-${row.name}`}
              className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-xs font-medium text-accent transition-colors hover:bg-accent-soft hover:underline"
            >
              <span>{copy.jumpToK8sShort}</span>
              <ArrowUpRight className="h-3 w-3 shrink-0" aria-hidden="true" />
            </PluginLink>
          )
        },
      },
    ],
    [copy],
  )

  const apps = useMemo(() => data?.applications ?? [], [data?.applications])
  const sortedApps = useMemo(
    () =>
      [...apps].sort((a, b) => {
        const rankDiff = appAttentionRank(a) - appAttentionRank(b)
        if (rankDiff !== 0) return rankDiff
        return a.name.localeCompare(b.name)
      }),
    [apps],
  )
  const filteredApps = useMemo(() => {
    if (appFilter === "attention") {
      return sortedApps.filter(
        (app) => app.health_status !== "Healthy" || app.sync_status !== "Synced",
      )
    }
    if (appFilter === "out_of_sync") {
      return sortedApps.filter((app) => app.sync_status !== "Synced")
    }
    return sortedApps
  }, [appFilter, sortedApps])

  const handleOpenDeepLinkApp = useCallback(
    (appName: string) => {
      void loadDetail(appName)
    },
    [loadDetail],
  )

  if (loading && !data) {
    return <StatePanel kind="loading" title={copy.loadingTitle} />
  }

  if (error && !data) {
    return <StatePanel kind="error" title={copy.errorTitle} description={error} onRetry={loadApplications} />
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

  const syncedCount = apps.filter((a) => a.sync_status === "Synced").length
  const outOfSyncCount = apps.filter((a) => a.sync_status !== "Synced").length
  const healthyCount = apps.filter((a) => a.health_status === "Healthy").length
  const attentionCount = apps.filter((a) => a.health_status !== "Healthy").length
  const needsAttentionCount = apps.filter(
    (a) => a.health_status !== "Healthy" || a.sync_status !== "Synced",
  ).length

  const filterToolbar = (
    <div
      className="inline-flex flex-wrap items-center rounded-md border border-line bg-panel p-0.5"
      role="group"
      aria-label={copy.filterLabel}
      data-testid="argocd-filter-pills"
    >
      {(
        [
          { id: "all", label: copy.filterAll, count: apps.length },
          { id: "attention", label: copy.filterAttention, count: needsAttentionCount },
          { id: "out_of_sync", label: copy.filterOutOfSync, count: outOfSyncCount },
        ] as const
      ).map((opt) => (
        <button
          key={opt.id}
          type="button"
          aria-pressed={appFilter === opt.id}
          data-testid={`argocd-filter-${opt.id}`}
          onClick={() => setAppFilter(opt.id)}
          className={`inline-flex items-center gap-1 rounded px-2 py-0.5 text-xs font-medium transition-colors ${
            appFilter === opt.id ? "bg-accent-soft text-accent" : "text-muted hover:text-ink"
          }`}
        >
          <span>{opt.label}</span>
          <span className="text-[11px] opacity-75 tabular-nums">{opt.count}</span>
        </button>
      ))}
    </div>
  )

  const detailCommitUrl = appDetail
    ? buildCommitUrl(appDetail.repo_url, appDetail.revision)
    : null

  const confirmRequest: ConfirmActionRequest | null = dialogState
    ? {
        title: `${copy.confirmTitle}: ${actionLabel(dialogState.action)}`,
        description: dialogState.preview.summary,
        risk: dialogState.preview.risk,
        targetLabel: copy.confirmTarget,
        targetValue: dialogState.preview.target,
        confirmButtonLabel: copy.confirmBtn,
        cancelButtonLabel: copy.cancelBtn,
        warningBanner: dialogState.preview.warnings.length > 0
          ? dialogState.preview.warnings.join(" · ")
          : undefined,
        details: [
          { label: copy.detailAction, value: dialogState.preview.action_id },
          ...(dialogState.revisionId !== undefined
            ? [{ label: copy.historyId, value: `#${dialogState.revisionId}` }]
            : []),
          { label: copy.detailExpires, value: dialogState.preview.expires_at },
        ],
      }
    : null

  return (
    <div className="space-y-4">
      {inRouter ? (
        <AppDeepLinkBridge
          configured={Boolean(data?.configured)}
          onOpenApp={handleOpenDeepLinkApp}
          clearSignal={deepLinkClearSignal}
        />
      ) : null}

      <PageHeader
        title={copy.title}
        meta={
          <div className="flex flex-wrap items-center gap-2 text-xs tabular-nums" data-testid="argocd-header-meta">
            <span className={outOfSyncCount > 0 ? "font-medium text-warning-ink" : "text-muted"}>
              {syncedCount}/{apps.length} {copy.metaSynced}
            </span>
            <span className="text-muted/50" aria-hidden="true">·</span>
            <span className={attentionCount > 0 ? "font-medium text-danger-ink" : "text-muted"}>
              {healthyCount}/{apps.length} {copy.metaHealthy}
            </span>
            {outOfSyncCount > 0 ? (
              <button
                type="button"
                onClick={() => setAppFilter("out_of_sync")}
                data-testid="argocd-outofsync-filter-btn"
                className="cursor-pointer rounded focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent"
              >
                <Badge tone="warning" className="tabular-nums hover:brightness-95">
                  {outOfSyncCount} {copy.outOfSyncApps}
                </Badge>
              </button>
            ) : null}
            {attentionCount > 0 ? (
              <button
                type="button"
                onClick={() => setAppFilter("attention")}
                data-testid="argocd-attention-filter-btn"
                className="cursor-pointer rounded focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent"
              >
                <Badge tone="danger" className="tabular-nums hover:brightness-95">
                  {attentionCount} {copy.degradedApps}
                </Badge>
              </button>
            ) : null}
            {data?.read_only ? <Badge tone="warning">{copy.readOnlyBadge}</Badge> : null}
          </div>
        }
        actions={
          <div className="flex flex-wrap items-center gap-2">
            {data?.argocd_web_url ? (
              <a
                href={data.argocd_web_url}
                target="_blank"
                rel="noreferrer"
                className="inline-flex h-8 items-center gap-1.5 rounded-md border border-line bg-panel px-2.5 text-xs font-medium text-ink transition-colors hover:bg-neutral-soft"
              >
                <span>{copy.openArgo}</span>
                <ExternalLink className="h-3.5 w-3.5 text-muted" aria-hidden="true" />
              </a>
            ) : null}
            <Button
              variant="secondary"
              size="small"
              aria-label={copy.refreshList}
              title={copy.refreshList}
              disabled={loading}
              onClick={() => void loadApplications()}
              className="h-8 w-8 p-0"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} aria-hidden="true" />
            </Button>
          </div>
        }
      />

      {notice ? (
        <div
          role="status"
          data-testid="argocd-action-notice"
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

      <DataTable
        columns={columns}
        rows={filteredApps}
        rowKey={(row) => row.name}
        density="compact"
        searchable
        searchPlaceholder={copy.searchPlaceholder}
        toolbar={filterToolbar}
        loading={loading}
        emptyTitle={appFilter !== "all" ? copy.filterEmptyTitle : copy.emptyTitle}
        emptyDescription={appFilter !== "all" ? copy.filterEmptyDescription : undefined}
        onRowClick={(row) => void loadDetail(row.name)}
        data-testid="argocd-apps-table"
      />

      <Sheet
        open={selectedAppName !== null}
        onClose={closeDetail}
        title={selectedAppName ?? copy.treeTitle}
        meta={
          appDetail ? (
            <>
              <Status value={appDetail.sync_status} />
              <Status
                value={appDetail.health_status}
                tone={resolveHealthStatus(appDetail.health_status, copy).tone}
                label={resolveHealthStatus(appDetail.health_status, copy).label}
              />
              <span className="font-mono text-muted">
                {appDetail.project} / {appDetail.namespace || "—"}
              </span>
              {appDetail.revision ? (
                detailCommitUrl ? (
                  <a
                    href={detailCommitUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    title={copy.openCommitTooltip}
                    data-testid="argocd-detail-commit-link"
                    className="inline-flex items-center gap-1 font-mono text-accent hover:underline tabular-nums"
                  >
                    <span>@{shortRevision(appDetail.revision)}</span>
                    <ExternalLink className="h-3 w-3" aria-hidden="true" />
                  </a>
                ) : (
                  <span className="font-mono text-ink tabular-nums">
                    @{shortRevision(appDetail.revision)}
                  </span>
                )
              ) : null}
            </>
          ) : (
            <span>{copy.treeTitle}</span>
          )
        }
        actions={
          selectedAppName ? (
            <div className="flex items-center gap-2">
              {appDetail?.allowed_actions.includes("sync") ? (
                <Button
                  type="button"
                  variant="primary"
                  size="small"
                  disabled={previewPending}
                  onClick={() => void openPreSyncReview(appDetail.name)}
                >
                  <Play className="mr-1 h-3.5 w-3.5" aria-hidden="true" />
                  {copy.actionSync}
                </Button>
              ) : null}
              {appDetail?.web_url ? (
                <a
                  href={appDetail.web_url}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex h-8 items-center gap-1.5 rounded-md border border-line bg-panel px-2.5 text-xs font-medium text-ink transition-colors hover:bg-neutral-soft"
                >
                  <span>{copy.openArgo}</span>
                  <ExternalLink className="h-3.5 w-3.5 text-muted" aria-hidden="true" />
                </a>
              ) : null}
              <Button
                type="button"
                variant="secondary"
                size="small"
                disabled={detailLoading}
                onClick={() => void handleRefreshDetail()}
              >
                <RefreshCw className={`h-3.5 w-3.5 ${detailLoading ? "animate-spin" : ""}`} aria-hidden="true" />
                {copy.refreshList}
              </Button>
            </div>
          ) : null
        }
        size="xl"
        data-testid="argocd-tree-drawer"
      >
        <div data-rf-plugin="gitops_argocd" className="space-y-4">
          {detailLoading && !appDetail ? (
            <StatePanel kind="loading" title={copy.treeLoading} />
          ) : detailError ? (
            <StatePanel
              kind="error"
              title={copy.treeError}
              description={detailError}
              onRetry={() => (selectedAppName ? loadDetail(selectedAppName) : Promise.resolve())}
            />
          ) : appDetail ? (
            <>
              <div
                role="tablist"
                aria-label={appDetail.name}
                className="flex flex-wrap items-center gap-1 border-b border-line"
              >
                <button
                  type="button"
                  role="tab"
                  aria-selected={detailTab === "resources"}
                  onClick={() => handleSelectTab("resources")}
                  data-testid="argocd-tab-resources"
                  className={`-mb-px inline-flex items-center gap-1.5 border-b-2 px-3 py-2 text-xs font-medium transition-colors ${
                    detailTab === "resources"
                      ? "border-accent text-ink"
                      : "border-transparent text-muted hover:text-ink"
                  }`}
                >
                  <Layers className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>
                    {copy.tabResources} ({appDetail.resources.length})
                  </span>
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={detailTab === "diff"}
                  onClick={() => handleSelectTab("diff")}
                  data-testid="argocd-tab-diff"
                  className={`-mb-px inline-flex items-center gap-1.5 border-b-2 px-3 py-2 text-xs font-medium transition-colors ${
                    detailTab === "diff"
                      ? "border-accent text-ink"
                      : "border-transparent text-muted hover:text-ink"
                  }`}
                >
                  <FileDiff className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{copy.tabDiff}</span>
                  {appDetail.out_of_sync_count > 0 ? (
                    <Badge tone="warning" className="tabular-nums">
                      {appDetail.out_of_sync_count}
                    </Badge>
                  ) : null}
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={detailTab === "history"}
                  onClick={() => handleSelectTab("history")}
                  data-testid="argocd-tab-history"
                  className={`-mb-px inline-flex items-center gap-1.5 border-b-2 px-3 py-2 text-xs font-medium transition-colors ${
                    detailTab === "history"
                      ? "border-accent text-ink"
                      : "border-transparent text-muted hover:text-ink"
                  }`}
                >
                  <History className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>
                    {copy.tabHistory} ({(appDetail.history ?? []).length})
                  </span>
                </button>
              </div>

              {detailTab === "resources" ? (
                <DataTable
                  columns={resourceColumns}
                  rows={appDetail.resources}
                  rowKey={(r) => r.uid || `${r.kind}:${r.namespace}:${r.name}:${r.depth ?? 0}`}
                  density="compact"
                  searchable
                  emptyTitle={copy.treeEmpty}
                  data-testid="argocd-resources-table"
                />
              ) : detailTab === "diff" ? (
                <DiffViewerPanel
                  diff={detailDiff}
                  loading={detailDiffLoading}
                  error={detailDiffError}
                  onRetry={() => loadDetailDiff(appDetail.name)}
                />
              ) : (
                <SyncHistoryPanel
                  detail={appDetail}
                  readOnly={Boolean(data?.read_only)}
                  previewPending={previewPending}
                  onRollback={(revisionId) =>
                    void triggerPreview(appDetail.name, "rollback", revisionId)
                  }
                />
              )}
            </>
          ) : null}
        </div>
      </Sheet>

      <PreSyncReviewSheet
        appName={preSyncAppName}
        diff={preSyncDiff}
        loading={preSyncDiffLoading}
        error={preSyncDiffError}
        previewPending={previewPending}
        onRetry={() => (preSyncAppName ? loadPreSyncDiff(preSyncAppName) : Promise.resolve())}
        onCancel={closePreSyncReview}
        onProceed={() => void handleProceedPreSync()}
      />

      <ConfirmActionDialog
        open={dialogState !== null}
        request={confirmRequest}
        pending={executePending}
        error={executeError}
        onConfirm={() => void handleConfirm()}
        onCancel={() => {
          if (!executePending) {
            setDialogState(null)
            setExecuteError(null)
          }
        }}
      />
    </div>
  )
}
