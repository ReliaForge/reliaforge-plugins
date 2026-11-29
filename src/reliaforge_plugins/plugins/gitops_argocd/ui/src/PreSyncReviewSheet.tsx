import { Button, Sheet, useLocale } from "@reliaforge/plugin-sdk"
import { AlertTriangle, Info, Play } from "lucide-react"
import { DiffViewerPanel } from "./DiffViewerPanel"
import { getArgocdCopy } from "./i18n"
import type { ArgoApplicationDiffResponse } from "./types"

interface PreSyncReviewSheetProps {
  appName: string | null
  diff: ArgoApplicationDiffResponse | null
  loading: boolean
  error: string | null
  previewPending: boolean
  onRetry: () => Promise<void>
  onCancel: () => void
  onProceed: () => void
}

export function PreSyncReviewSheet({
  appName,
  diff,
  loading,
  error,
  previewPending,
  onRetry,
  onCancel,
  onProceed,
}: PreSyncReviewSheetProps) {
  const { locale } = useLocale()
  const copy = getArgocdCopy(locale)
  const hasNoDiff = Boolean(diff && !loading && !error && !diff.has_diff)

  return (
    <Sheet
      open={appName !== null}
      onClose={onCancel}
      title={appName ? `${copy.preSyncTitle}: ${appName}` : copy.preSyncTitle}
      size="xl"
      data-testid="argocd-presync-sheet"
    >
      <div data-rf-plugin="gitops_argocd" className="space-y-4">
        {hasNoDiff ? (
          <div
            data-testid="argocd-presync-nodrift-notice"
            className="flex items-start gap-2 rounded-lg border border-warning/30 bg-warning-soft px-3.5 py-2.5 text-xs text-warning-ink"
          >
            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
            <span>{copy.preSyncNoDriftNotice}</span>
          </div>
        ) : (
          <div className="flex items-start gap-2 rounded-lg border border-line bg-panel-inset px-3.5 py-2.5 text-xs text-muted">
            <Info className="mt-0.5 h-3.5 w-3.5 shrink-0 text-accent" aria-hidden="true" />
            <span>{copy.preSyncNotice}</span>
          </div>
        )}

        <DiffViewerPanel diff={diff} loading={loading} error={error} onRetry={onRetry} />

        <div className="flex flex-wrap items-center justify-end gap-2 border-t border-line pt-3">
          <Button type="button" variant="secondary" disabled={previewPending} onClick={onCancel}>
            {copy.cancelBtn}
          </Button>
          <Button
            type="button"
            variant={hasNoDiff ? "secondary" : "primary"}
            disabled={previewPending || loading}
            onClick={onProceed}
            data-testid="argocd-presync-proceed"
          >
            <Play className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />
            {hasNoDiff ? copy.preSyncForceProceed : copy.preSyncProceed}
          </Button>
        </div>
      </div>
    </Sheet>
  )
}
