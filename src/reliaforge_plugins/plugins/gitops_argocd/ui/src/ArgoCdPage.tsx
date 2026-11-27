import {
  Badge,
  Button,
  ConfirmActionDialog,
  DataTable,
  PageHeader,
  StatePanel,
  apiFetch,
  useLocale,
  type ConfirmActionRequest,
  type DataTableColumn,
  type PluginPageProps,
} from "@reliaforge/plugin-sdk"
import { ExternalLink, GitBranch, Layers, RefreshCw, RotateCw, X } from "lucide-react"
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

function syncTone(status: string): "success" | "warning" | "neutral" {
  if (status === "Synced") return "success"
  if (status === "OutOfSync") return "warning"
  return "neutral"
}

function healthTone(status: string): "success" | "warning" | "danger" | "neutral" {
  if (status === "Healthy") return "success"
  if (status === "Progressing") return "warning"
  if (status === "Degraded" || status === "Missing") return "danger"
  return "neutral"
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

  useEffect(() => {
    if (!selectedAppName) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !dialogState) {
        closeDetail()
      }
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [closeDetail, dialogState, selectedAppName])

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
        accessor: (row) => row.name,
        cell: (row) => (
          <div className="flex items-center gap-2">
            <GitBranch className="h-3.5 w-3.5 shrink-0 text-accent" aria-hidden="true" />
            <span className="font-semibold text-ink">{row.name}</span>
          </div>
        ),
      },
      {
        id: "project",
        header: copy.colProject,
        accessor: (row) => `${row.project}/${row.namespace}`,
        cell: (row) => (
          <span className="font-mono text-xs text-muted">
            {row.project} / {row.namespace}
          </span>
        ),
      },
      {
        id: "sync_status",
        header: copy.colSync,
        accessor: (row) => row.sync_status,
        cell: (row) => (
          <div className="flex items-center gap-1.5">
            <Badge tone={syncTone(row.sync_status)}>{row.sync_status}</Badge>
            {row.out_of_sync_count > 0 ? (
              <span className="text-[11px] font-medium text-warning-ink tabular-nums">
                ({copy.outOfSyncCount.replace("{count}", String(row.out_of_sync_count))})
              </span>
            ) : null}
          </div>
        ),
      },
      {
        id: "health_status",
        header: copy.colHealth,
        accessor: (row) => row.health_status,
        cell: (row) => <Badge tone={healthTone(row.health_status)}>{row.health_status}</Badge>,
      },
      {
        id: "revision",
        header: copy.colRevision,
        accessor: (row) => row.revision,
        cell: (row) => (
          <span className="rounded border border-line bg-canvas px-1.5 py-0.5 font-mono text-xs text-ink tabular-nums">
            {row.revision ? row.revision.slice(0, 8) : "—"}
          </span>
        ),
      },
      {
        id: "policy",
        header: copy.colPolicy,
        accessor: (row) => `${row.self_heal}-${row.prune}`,
        cell: (row) => (
          <div className="flex flex-wrap gap-1">
            {row.self_heal ? <Badge tone="success">{copy.selfHeal}</Badge> : null}
            {row.prune ? <Badge tone="warning">{copy.prune}</Badge> : null}
            {!row.self_heal && !row.prune ? <span className="text-xs text-muted">—</span> : null}
          </div>
        ),
      },
      {
        id: "actions",
        header: copy.colActions,
        align: "right",
        cell: (row) => (
          <div className="flex flex-wrap items-center justify-end gap-1.5" onClick={(e) => e.stopPropagation()}>
            {(["refresh", "hard_refresh", "sync"] as const).map((act) => {
              const allowed = row.allowed_actions.includes(act)
              return (
                <Button
                  key={act}
                  type="button"
                  variant={act === "sync" ? "primary" : "secondary"}
                  size="small"
                  disabled={!allowed || previewPending}
                  onClick={() => void triggerPreview(row.name, act)}
                >
                  {actionLabel(act)}
                </Button>
              )
            })}
            <Button
              type="button"
              variant="ghost"
              size="small"
              onClick={() => void loadDetail(row.name)}
            >
              <Layers className="h-3.5 w-3.5" aria-hidden="true" />
              {copy.inspectTree}
            </Button>
            {row.web_url ? (
              <a
                href={row.web_url}
                target="_blank"
                rel="noreferrer"
                className="inline-flex h-9 items-center gap-1 rounded-md border border-line bg-panel px-2.5 text-xs font-medium text-ink transition-colors hover:bg-neutral-soft"
              >
                <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
                {copy.openExternalApp}
              </a>
            ) : null}
          </div>
        ),
      },
    ],
    [actionLabel, copy, loadDetail, previewPending, triggerPreview],
  )

  const resourceColumns = useMemo<DataTableColumn<ArgoResource>[]>(
    () => [
      {
        id: "kind",
        header: copy.resKind,
        accessor: (row) => row.kind,
        cell: (row) => <span className="font-mono text-xs font-semibold text-ink">{row.kind}</span>,
      },
      {
        id: "namespace",
        header: copy.resNamespace,
        accessor: (row) => row.namespace,
        cell: (row) => <span className="font-mono text-xs text-muted">{row.namespace || "cluster"}</span>,
      },
      {
        id: "name",
        header: copy.resName,
        accessor: (row) => row.name,
        cell: (row) => <span className="font-mono text-xs text-ink">{row.name}</span>,
      },
      {
        id: "status",
        header: copy.resSync,
        accessor: (row) => row.status,
        cell: (row) => <Badge tone={syncTone(row.status)}>{row.status}</Badge>,
      },
      {
        id: "health",
        header: copy.resHealth,
        accessor: (row) => row.health,
        cell: (row) => <Badge tone={healthTone(row.health)}>{row.health}</Badge>,
      },
    ],
    [copy],
  )

  if (loading && !data) {
    return <StatePanel kind="loading" title={copy.loadingTitle} description={copy.loadingDescription} />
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
    <div className="space-y-6">
      <PageHeader
        eyebrow={copy.eyebrow}
        title={copy.title}
        description={copy.description}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            {data?.read_only ? <Badge tone="warning">{copy.readOnlyBadge}</Badge> : null}
            {data?.argocd_web_url ? (
              <a
                href={data.argocd_web_url}
                target="_blank"
                rel="noreferrer"
                className="inline-flex h-10 items-center gap-2 rounded-md border border-line bg-panel px-4 text-sm font-medium text-ink transition-colors hover:bg-neutral-soft"
              >
                <ExternalLink className="h-4 w-4" aria-hidden="true" />
                {copy.openArgo}
              </a>
            ) : null}
            <Button variant="secondary" disabled={loading} onClick={() => void loadApplications()}>
              <RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} aria-hidden="true" />
              {copy.refreshList}
            </Button>
          </div>
        }
      />

      {notice ? (
        <div
          role="status"
          data-testid="argocd-action-notice"
          className="flex items-center justify-between gap-3 rounded-lg border border-success-ink/20 bg-success-soft px-4 py-2.5 text-xs text-success-ink"
        >
          <span>{notice}</span>
          <button type="button" onClick={() => setNotice(null)} className="font-semibold hover:underline">
            {copy.close}
          </button>
        </div>
      ) : null}

      {error ? (
        <div role="alert" className="rounded-lg border border-danger-ink/20 bg-danger-soft px-4 py-3 text-xs text-danger-ink">
          {error}
        </div>
      ) : null}

      <section className="overflow-hidden rounded-lg border border-line bg-panel">
        <div className="grid grid-cols-2 md:grid-cols-5">
          {[
            { label: copy.totalApps, value: apps.length, cls: "text-ink" },
            { label: copy.syncedApps, value: syncedCount, cls: "text-success-ink" },
            { label: copy.outOfSyncApps, value: outOfSyncCount, cls: outOfSyncCount > 0 ? "text-warning-ink" : "text-ink" },
            { label: copy.healthyApps, value: healthyCount, cls: "text-success-ink" },
            { label: copy.degradedApps, value: attentionCount, cls: attentionCount > 0 ? "text-danger-ink" : "text-ink" },
          ].map((tile) => (
            <div
              key={tile.label}
              className="border-b border-line px-4 py-3.5 odd:border-r last:col-span-2 last:border-b-0 last:border-r-0 md:border-b-0 md:border-r md:last:col-span-1 md:last:border-r-0"
            >
              <p className="text-[11px] text-muted">{tile.label}</p>
              <p className={`mt-1 text-lg font-semibold tabular-nums ${tile.cls}`}>{tile.value}</p>
            </div>
          ))}
        </div>
      </section>

      <DataTable
        columns={columns}
        rows={apps}
        rowKey={(row) => row.name}
        searchable
        searchPlaceholder={copy.searchPlaceholder}
        loading={loading}
        emptyTitle={copy.emptyTitle}
        emptyDescription={copy.emptyDescription}
        initialSortColumnId="name"
        onRowClick={(row) => void loadDetail(row.name)}
        data-testid="argocd-apps-table"
      />

      {selectedAppName ? (
        <div
          className="fixed inset-0 z-40 flex justify-end bg-inverse/55"
          role="presentation"
          onClick={closeDetail}
        >
          <aside
            role="dialog"
            aria-modal="true"
            aria-label={`${copy.treeTitle} ${selectedAppName}`}
            data-testid="argocd-tree-drawer"
            className="flex h-full w-full max-w-3xl flex-col overflow-hidden border-l border-line bg-panel text-ink shadow-lift"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between gap-3 border-b border-line bg-canvas/60 px-5 py-4">
              <div className="min-w-0">
                <p className="text-[11px] font-semibold uppercase tracking-[0.16em] text-accent">
                  {copy.treeTitle}
                </p>
                <h2 className="mt-0.5 truncate text-base font-semibold text-ink">{selectedAppName}</h2>
              </div>
              <div className="flex items-center gap-2">
                <Button type="button" variant="secondary" size="small" disabled={detailLoading} onClick={() => void loadDetail(selectedAppName)}>
                  <RotateCw className={`h-3.5 w-3.5 ${detailLoading ? "animate-spin" : ""}`} aria-hidden="true" />
                  {copy.refreshList}
                </Button>
                <Button type="button" variant="ghost" size="small" autoFocus onClick={closeDetail}>
                  <X className="h-4 w-4" aria-hidden="true" />
                  {copy.close}
                </Button>
              </div>
            </div>

            <div className="flex-1 space-y-4 overflow-y-auto p-5">
              {detailLoading && !appDetail ? (
                <StatePanel kind="loading" title={copy.treeLoading} description={selectedAppName} />
              ) : detailError ? (
                <StatePanel kind="error" title={copy.treeError} description={detailError} onRetry={() => loadDetail(selectedAppName)} />
              ) : appDetail ? (
                <>
                  <div className="flex flex-wrap items-center gap-2 rounded-lg border border-line bg-canvas p-3 text-xs">
                    <Badge tone={syncTone(appDetail.sync_status)}>{appDetail.sync_status}</Badge>
                    <Badge tone={healthTone(appDetail.health_status)}>{appDetail.health_status}</Badge>
                    <span className="font-mono text-muted">
                      {appDetail.project} / {appDetail.namespace}
                    </span>
                    <span className="font-mono text-ink">@{appDetail.revision.slice(0, 8)}</span>
                  </div>
                  <DataTable
                    columns={resourceColumns}
                    rows={appDetail.resources}
                    rowKey={(r) => `${r.kind}:${r.namespace}:${r.name}`}
                    searchable
                    emptyTitle={copy.treeEmpty}
                    emptyDescription={selectedAppName}
                    data-testid="argocd-resources-table"
                  />
                </>
              ) : null}
            </div>
          </aside>
        </div>
      ) : null}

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
