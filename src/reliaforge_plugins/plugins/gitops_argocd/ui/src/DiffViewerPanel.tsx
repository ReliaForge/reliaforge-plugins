import { Badge, CodeDiffViewer, StatePanel, Status, useLocale } from "@reliaforge/plugin-sdk"
import { Lock } from "lucide-react"
import { getArgocdCopy } from "./i18n"
import type { ArgoApplicationDiffResponse } from "./types"

interface DiffViewerPanelProps {
  diff: ArgoApplicationDiffResponse | null
  loading: boolean
  error: string | null
  onRetry: () => Promise<void>
}

export function DiffViewerPanel({ diff, loading, error, onRetry }: DiffViewerPanelProps) {
  const { locale } = useLocale()
  const copy = getArgocdCopy(locale)

  if (loading && !diff) {
    return <StatePanel kind="loading" title={copy.diffLoading} />
  }

  if (error) {
    return (
      <StatePanel
        kind="error"
        title={copy.diffError}
        description={error}
        onRetry={onRetry}
      />
    )
  }

  if (!diff) {
    return null
  }

  return (
    <div className="space-y-3" data-testid="argocd-diff-panel">
      <div
        className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-line bg-panel-inset px-3 py-2 text-xs tabular-nums"
        data-testid="argocd-diff-summary"
      >
        <div className="flex items-center gap-2">
          <span className="font-medium text-ink">
            {copy.diffChangedLabel}: {diff.changed_resources}
          </span>
          <span className="text-muted/50" aria-hidden="true">
            ·
          </span>
          <span className="text-muted">
            {copy.diffTotalLabel}: {diff.total_resources}
          </span>
        </div>
        <Status value={diff.has_diff ? "OutOfSync" : "Synced"} />
      </div>

      {!diff.has_diff || diff.diffs.length === 0 ? (
        <StatePanel
          kind="empty"
          title={copy.diffEmptyTitle}
          description={copy.diffEmptyDescription}
        />
      ) : (
        <div className="space-y-3">
          {diff.diffs.map((item) => {
            const title = `${item.kind}/${item.name}${item.namespace ? ` (${item.namespace})` : ""}`
            return (
              <div
                key={`${item.group}:${item.kind}:${item.namespace}:${item.name}`}
                className="space-y-2 rounded-lg border border-line bg-panel p-3"
                data-testid="argocd-diff-resource-card"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono text-xs font-medium text-ink">{title}</span>
                    <Status value={item.status} />
                  </div>
                  {item.redacted ? (
                    <Badge tone="warning" data-testid="argocd-diff-redacted-badge">
                      <Lock className="mr-1 inline h-3 w-3" aria-hidden="true" />
                      {copy.redactedSecretBadge}
                    </Badge>
                  ) : null}
                </div>
                <CodeDiffViewer
                  unifiedDiff={item.unified_diff}
                  title={title}
                  emptyText={copy.diffEmptyTitle}
                />
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}
