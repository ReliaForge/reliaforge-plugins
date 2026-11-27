import {
  Badge,
  Button,
  ConfirmActionDialog,
  DataTable,
  PageHeader,
  RowActions,
  Sheet,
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
  type StatusTone,
} from "@reliaforge/plugin-sdk"
import { ExternalLink, GitBranch, Layers, Play, RefreshCw, RotateCw } from "lucide-react"
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { getArgocdCopy } from "./i18n"
import type {
  ActionExecuteResponse,
  ActionPreviewResponse,
  ArgoAction,
  ArgoApplication,
  ArgoApplicationDetailResponse,
  ArgoApplicationsResponse,
  ArgoResource,
} from "./types"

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
  preview: ActionPreviewResponse
}

export function ArgoCdPage(_props: PluginPageProps) {
  const { locale } = useLocale()
  const copy = getArgocdCopy(locale)

  const [data, setData] = useState<ArgoApplicationsResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  const [selectedAppName, setSelectedAppName] = useState<string | null>(null)
  const [appDetail, setAppDetail] = useState<ArgoApplicationDetailResponse | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState<string | null>(null)

  const [previewPending, setPreviewPending] = useState(false)
  const [dialogState, setDialogState] = useState<PendingDialogState | null>(null)
  const [executePending, setExecutePending] = useState(false)
  const [executeError, setExecuteError] = useState<string | null>(null)
  const detailRequestIdRef = useRef(0)

  const closeDetail = useCallback(() => {
    detailRequestIdRef.current += 1
    setSelectedAppName(null)
    setAppDetail(null)
    setDetailError(null)
    setDetailLoading(false)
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

  const loadDetail = useCallback(async (name: string) => {
    const reqId = ++detailRequestIdRef.current
    setSelectedAppName(name)
    setAppDetail(null)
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
  }, [copy.treeError])

  useEffect(() => {
    void loadApplications()
  }, [loadApplications])

  const triggerPreview = useCallback(
    async (appName: string, action: ArgoAction) => {
      setPreviewPending(true)
      setExecuteError(null)
      setError(null)
      try {
        const preview = await apiFetch<ActionPreviewResponse>(
          `/plugins/gitops_argocd/applications/${encodeURIComponent(appName)}/actions/preview`,
          { method: "POST", body: { action } },
        )
        setDialogState({ appName, action, preview })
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
        await loadDetail(targetName)
      }
    } catch (err) {
      setDialogState(null)
      setExecuteError(null)
      setError(err instanceof Error ? err.message : "Action execution failed")
    } finally {
      setExecutePending(false)
    }
  }, [copy.auditRecorded, dialogState, loadApplications, loadDetail, selectedAppName])

  const actionLabel = useCallback(
    (action: ArgoAction) => {
      if (action === "hard_refresh") return copy.actionHardRefresh
      if (action === "sync") return copy.actionSync
      return copy.actionRefresh
    },
    [copy.actionHardRefresh, copy.actionRefresh, copy.actionSync],
  )

  const columns = useMemo<DataTableColumn<ArgoApplication>[]>(
    () => [
      {
        id: "name",
        header: copy.colName,
        minWidth: "10rem",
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
        header: copy.colSync,
        width: "8rem",
        nowrap: true,
        accessor: (row) => row.sync_status,
        cell: (row) => (
          <div className="inline-flex items-center gap-1.5 whitespace-nowrap">
            <Status value={row.sync_status} />
            {row.out_of_sync_count > 0 ? (
              <span className="text-[11px] font-medium text-warning-ink tabular-nums">
                ({row.out_of_sync_count})
              </span>
            ) : null}
          </div>
        ),
      },
      {
        id: "health_status",
        header: copy.colHealth,
        width: "6.5rem",
        nowrap: true,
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
        cell: (row) => (
          <span className="inline-block rounded border border-line bg-panel-inset px-1.5 py-0.5 font-mono text-xs text-ink tabular-nums">
            {row.revision ? row.revision.slice(0, 8) : "—"}
          </span>
        ),
      },
      {
        id: "policy",
        header: copy.colPolicy,
        width: "8.5rem",
        nowrap: true,
        hideBelow: "xl",
        accessor: (row) => `${row.self_heal}-${row.prune}`,
        cell: (row) => (
          <div className="inline-flex items-center gap-1 whitespace-nowrap">
            {row.self_heal ? <Badge tone="success">{copy.selfHeal}</Badge> : null}
            {row.prune ? <Badge tone="warning">{copy.prune}</Badge> : null}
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
              onClick: () => void triggerPreview(row.name, "sync"),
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
              onClick: () => void triggerPreview(row.name, "sync"),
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
    [copy, loadDetail, previewPending, triggerPreview],
  )

  const resourceColumns = useMemo<DataTableColumn<ArgoResource>[]>(
    () => [
      {
        id: "kind",
        header: copy.resKind,
        width: "8rem",
        nowrap: true,
        accessor: (row) => row.kind,
        cell: (row) => <span className="font-mono text-xs font-medium text-ink">{row.kind}</span>,
      },
      {
        id: "namespace",
        header: copy.resNamespace,
        width: "8rem",
        nowrap: true,
        hideBelow: "sm",
        accessor: (row) => row.namespace,
        cell: (row) => <span className="font-mono text-xs text-muted">{row.namespace || "cluster"}</span>,
      },
      {
        id: "name",
        header: copy.resName,
        minWidth: "10rem",
        truncate: true,
        accessor: (row) => row.name,
        cell: (row) => <span className="font-mono text-xs text-ink">{row.name}</span>,
      },
      {
        id: "status",
        header: copy.resSync,
        width: "6.5rem",
        nowrap: true,
        accessor: (row) => row.status,
        cell: (row) => <Status value={row.status} />,
      },
      {
        id: "health",
        header: copy.resHealth,
        width: "6.5rem",
        nowrap: true,
        accessor: (row) => row.health,
        cell: (row) => {
          const resolved = resolveHealthStatus(row.health, copy)
          return <Status value={row.health} tone={resolved.tone} label={resolved.label} />
        },
      },
    ],
    [copy],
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

  const apps = data?.applications ?? []
  const syncedCount = apps.filter((a) => a.sync_status === "Synced").length
  const outOfSyncCount = apps.filter((a) => a.sync_status === "OutOfSync").length
  const healthyCount = apps.filter((a) => a.health_status === "Healthy").length
  const attentionCount = apps.filter((a) => a.health_status !== "Healthy").length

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
          { label: copy.detailExpires, value: dialogState.preview.expires_at },
        ],
      }
    : null

  return (
    <div className="space-y-4">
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
            <Button variant="secondary" size="small" disabled={loading} onClick={() => void loadApplications()}>
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} aria-hidden="true" />
              {copy.refreshList}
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

      <StatGrid data-testid="argocd-stat-grid">
        <StatTile label={copy.totalApps} value={apps.length} />
        <StatTile label={copy.syncedApps} value={syncedCount} tone={syncedCount === apps.length && apps.length > 0 ? "success" : "default"} />
        <StatTile label={copy.outOfSyncApps} value={outOfSyncCount} tone={outOfSyncCount > 0 ? "warning" : "default"} />
        <StatTile label={copy.healthyApps} value={healthyCount} tone={healthyCount === apps.length && apps.length > 0 ? "success" : "default"} />
        <StatTile label={copy.degradedApps} value={attentionCount} tone={attentionCount > 0 ? "danger" : "default"} />
      </StatGrid>

      <DataTable
        columns={columns}
        rows={apps}
        rowKey={(row) => row.name}
        density="compact"
        searchable
        searchPlaceholder={copy.searchPlaceholder}
        loading={loading}
        emptyTitle={copy.emptyTitle}
        initialSortColumnId="name"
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
                <span className="font-mono text-ink tabular-nums">@{appDetail.revision.slice(0, 8)}</span>
              ) : null}
            </>
          ) : (
            <span>{copy.treeTitle}</span>
          )
        }
        actions={
          selectedAppName ? (
            <div className="flex items-center gap-2">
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
                onClick={() => void loadDetail(selectedAppName)}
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
            <DataTable
              columns={resourceColumns}
              rows={appDetail.resources}
              rowKey={(r) => `${r.kind}:${r.namespace}:${r.name}`}
              density="compact"
              searchable
              emptyTitle={copy.treeEmpty}
              data-testid="argocd-resources-table"
            />
          ) : null}
        </div>
      </Sheet>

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
