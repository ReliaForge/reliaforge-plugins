import {
  Badge,
  Button,
  DataTable,
  RelativeTime,
  useLocale,
  type DataTableColumn,
} from "@reliaforge/plugin-sdk"
import { AlertTriangle, ExternalLink, RotateCcw } from "lucide-react"
import { useMemo } from "react"
import { getArgocdCopy } from "./i18n"
import type { ArgoApplicationDetailResponse, ArgoRevisionHistoryItem } from "./types"
import { buildCommitUrl, shortRevision } from "./utils"

interface SyncHistoryPanelProps {
  detail: ArgoApplicationDetailResponse
  readOnly: boolean
  previewPending: boolean
  onRollback: (revisionId: number) => void
}

export function SyncHistoryPanel({
  detail,
  readOnly,
  previewPending,
  onRollback,
}: SyncHistoryPanelProps) {
  const { locale } = useLocale()
  const copy = getArgocdCopy(locale)

  const history = useMemo(() => detail.history ?? [], [detail.history])
  const latestId = history[0]?.id ?? null
  const blockedDueToAutoPolicy = Boolean(detail.auto_sync || detail.self_heal)
  const isRollbackBlocked = Boolean(detail.rollback_blocked_reason || blockedDueToAutoPolicy)
  const canRollback =
    !readOnly && detail.allowed_actions.includes("rollback") && !isRollbackBlocked
  const blockedMessage =
    locale === "zh" &&
    (blockedDueToAutoPolicy ||
      !detail.rollback_blocked_reason ||
      /automated sync|self-heal/i.test(detail.rollback_blocked_reason))
      ? copy.rollbackBlockedFallback
      : (detail.rollback_blocked_reason ?? copy.rollbackBlockedFallback)

  const columns = useMemo<DataTableColumn<ArgoRevisionHistoryItem>[]>(
    () => [
      {
        id: "id",
        header: copy.historyId,
        width: "7.5rem",
        nowrap: true,
        accessor: (row) => row.id,
        cell: (row) => (
          <div className="inline-flex items-center gap-1.5">
            <span className="font-mono text-xs font-medium text-ink tabular-nums">#{row.id}</span>
            {row.id === latestId ? <Badge tone="info">{copy.currentBadge}</Badge> : null}
          </div>
        ),
      },
      {
        id: "revision",
        header: copy.historyRevision,
        width: "8rem",
        nowrap: true,
        accessor: (row) => row.revision,
        cell: (row) => {
          const shortSha = shortRevision(row.revision)
          const commitUrl = buildCommitUrl(row.source_repo || detail.repo_url, row.revision)
          if (commitUrl) {
            return (
              <a
                href={commitUrl}
                target="_blank"
                rel="noopener noreferrer"
                title={copy.openCommitTooltip}
                data-testid={`argocd-history-commit-link-${row.id}`}
                className="inline-flex items-center gap-1 rounded border border-line bg-panel-inset px-1.5 py-0.5 font-mono text-xs text-accent tabular-nums transition-colors hover:border-accent/40 hover:underline"
              >
                <span>{shortSha}</span>
                <ExternalLink className="h-3 w-3 shrink-0" aria-hidden="true" />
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
        id: "deployed_at",
        header: copy.historyDeployedAt,
        width: "8.5rem",
        nowrap: true,
        hideBelow: "sm",
        accessor: (row) => row.deployed_at,
        cell: (row) => <RelativeTime value={row.deployed_at || null} className="text-xs text-muted" />,
      },
      {
        id: "initiated_by",
        header: copy.historyInitiatedBy,
        width: "8rem",
        truncate: true,
        hideBelow: "md",
        accessor: (row) => row.initiated_by,
        cell: (row) => {
          const raw = row.initiated_by.trim()
          const label = raw.toLowerCase() === "automated" ? copy.initiatedAutomated : raw || "—"
          return <span className="text-xs text-muted">{label}</span>
        },
      },
      {
        id: "source_repo",
        header: copy.historySourceRepo,
        minWidth: "10rem",
        truncate: true,
        hideBelow: "lg",
        accessor: (row) => row.source_repo,
        cell: (row) => <span className="font-mono text-xs text-muted">{row.source_repo || "—"}</span>,
      },
      {
        id: "actions",
        header: copy.historyActions,
        width: "7rem",
        align: "right",
        nowrap: true,
        sticky: "right",
        cell: (row) => {
          const isCurrent = row.id === latestId
          const disabled = isCurrent || !canRollback || previewPending
          const hint = isCurrent
            ? copy.currentRevisionHint
            : isRollbackBlocked
              ? blockedMessage
              : !canRollback
                ? copy.actionDisabledHint
                : undefined
          return (
            <Button
              type="button"
              variant="secondary"
              size="small"
              disabled={disabled}
              title={hint}
              onClick={() => onRollback(row.id)}
              data-testid={`argocd-rollback-btn-${row.id}`}
            >
              <RotateCcw className="mr-1 h-3 w-3" aria-hidden="true" />
              {copy.actionRollback}
            </Button>
          )
        },
      },
    ],
    [
      blockedMessage,
      canRollback,
      copy,
      detail.repo_url,
      isRollbackBlocked,
      latestId,
      onRollback,
      previewPending,
    ],
  )

  return (
    <div className="space-y-3" data-testid="argocd-history-panel">
      {isRollbackBlocked ? (
        <div
          role="alert"
          data-testid="argocd-rollback-blocked-banner"
          className="flex items-start gap-2 rounded-lg border border-warning/30 bg-warning-soft px-3.5 py-2.5 text-xs text-warning-ink"
        >
          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
          <span>{blockedMessage}</span>
        </div>
      ) : null}

      <DataTable
        columns={columns}
        rows={history}
        rowKey={(row) => String(row.id)}
        density="compact"
        emptyTitle={copy.historyEmpty}
        emptyDescription={copy.historyEmptyDescription}
        data-testid="argocd-history-table"
      />
    </div>
  )
}
