import {
  Badge,
  CodeDiffViewer,
  Sheet,
  StatePanel,
  Status,
  useLocale,
} from "@reliaforge/plugin-sdk"
import { getDockerCopy } from "./i18n"
import type { DockerStackDiffResponse } from "./types"

export function StackDiffSheet({
  project,
  diff,
  loading,
  error,
  onRetry,
  onClose,
}: {
  project: string | null
  diff: DockerStackDiffResponse | null
  loading: boolean
  error: string | null
  onRetry: () => Promise<void>
  onClose: () => void
}) {
  const { locale } = useLocale()
  const copy = getDockerCopy(locale)

  return (
    <Sheet
      open={project !== null}
      onClose={onClose}
      title={project ? `${copy.diffTitle}: ${project}` : copy.diffTitle}
      size="xl"
      data-testid="docker-stack-diff-sheet"
      meta={
        diff ? (
          <div data-rf-plugin="docker_compose" className="flex flex-wrap items-center gap-2 text-xs">
            <Status
              value={diff.has_changes ? "warning" : "healthy"}
              tone={diff.has_changes ? "warning" : "success"}
              label={diff.has_changes ? copy.diffDrift : copy.diffInSync}
            />
            <span className="font-mono text-muted">{diff.compose_file}</span>
          </div>
        ) : null
      }
    >
      <div data-rf-plugin="docker_compose" className="space-y-3">
        {loading && !diff ? (
          <StatePanel kind="loading" title={copy.diffLoading} />
        ) : error ? (
          <StatePanel
            kind="error"
            title={copy.diffError}
            description={error}
            onRetry={onRetry}
          />
        ) : diff ? (
          <>
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-line bg-panel-inset px-3 py-2 text-xs">
              <span className="text-ink">{diff.summary}</span>
              <div className="flex flex-wrap items-center gap-1.5">
                {diff.redacted_envs && diff.redacted_envs.length > 0 ? (
                  <Badge tone="warning">
                    {copy.redactedSecretsLabel}: {diff.redacted_envs.join(", ")}
                  </Badge>
                ) : null}
                {diff.services_changed.length > 0 ? (
                  <>
                    <span className="text-muted">{copy.diffChangedServices}:</span>
                    {diff.services_changed.map((svc) => (
                      <Badge key={svc} tone="warning">
                        {svc}
                      </Badge>
                    ))}
                  </>
                ) : null}
              </div>
            </div>
            <CodeDiffViewer
              unifiedDiff={diff.unified_diff}
              title={diff.compose_file}
              emptyText={copy.diffNoChanges}
            />
          </>
        ) : null}
      </div>
    </Sheet>
  )
}
