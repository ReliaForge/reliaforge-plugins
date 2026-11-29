import { Badge, Button, RelativeTime } from "@reliaforge/plugin-sdk"
import { Camera, RotateCcw, Trash2 } from "lucide-react"
import type { FormEvent } from "react"
import type { getProxmoxCopy } from "./i18n"
import type { ProxmoxGuest, ProxmoxSnapshotItem } from "./types"

type Copy = ReturnType<typeof getProxmoxCopy>

export function GuestSnapshotsSection({
  guest,
  snapshots,
  loading,
  error,
  canMutate,
  snapName,
  onSnapNameChange,
  snapDesc,
  onSnapDescChange,
  includeRam,
  onIncludeRamChange,
  onCreateSnapshot,
  onRollbackSnapshot,
  onDeleteSnapshot,
  copy,
}: {
  guest: ProxmoxGuest
  snapshots: ProxmoxSnapshotItem[]
  loading: boolean
  error: string | null
  canMutate: boolean
  snapName: string
  onSnapNameChange: (value: string) => void
  snapDesc: string
  onSnapDescChange: (value: string) => void
  includeRam: boolean
  onIncludeRamChange: (checked: boolean) => void
  onCreateSnapshot: () => void
  onRollbackSnapshot: (snapname: string) => void
  onDeleteSnapshot: (snapname: string) => void
  copy: Copy
}) {
  const handleSubmit = (event: FormEvent) => {
    event.preventDefault()
    if (!canMutate || !snapName.trim()) return
    onCreateSnapshot()
  }

  return (
    <div className="space-y-4" data-testid="proxmox-guest-snapshots-panel">
      {!canMutate ? (
        <p className="rounded-lg border border-line bg-panel-inset px-3.5 py-2.5 text-xs text-muted">
          {copy.snapshotsReadOnlyHint}
        </p>
      ) : (
        <form
          onSubmit={handleSubmit}
          data-testid="proxmox-create-snapshot-form"
          className="space-y-3 rounded-lg border border-line bg-panel-inset p-3.5"
        >
          <div className="flex items-center gap-1.5 text-xs font-semibold text-ink">
            <Camera className="h-3.5 w-3.5 text-accent" aria-hidden="true" />
            <span>{copy.snapshotCreateHeading}</span>
          </div>
          <div className="grid gap-2.5 sm:grid-cols-2">
            <label className="space-y-1 text-xs">
              <span className="block font-medium text-muted">{copy.snapshotNameLabel}</span>
              <input
                type="text"
                value={snapName}
                onChange={(e) => onSnapNameChange(e.target.value)}
                placeholder={copy.snapshotNamePlaceholder}
                aria-label={copy.snapshotNameLabel}
                className="h-8 w-full rounded-md border border-line bg-panel px-2.5 text-xs text-ink placeholder:text-muted focus:border-accent focus:outline-none"
              />
            </label>
            <label className="space-y-1 text-xs">
              <span className="block font-medium text-muted">{copy.snapshotDescLabel}</span>
              <input
                type="text"
                value={snapDesc}
                onChange={(e) => onSnapDescChange(e.target.value)}
                placeholder={copy.snapshotDescPlaceholder}
                aria-label={copy.snapshotDescLabel}
                className="h-8 w-full rounded-md border border-line bg-panel px-2.5 text-xs text-ink placeholder:text-muted focus:border-accent focus:outline-none"
              />
            </label>
          </div>
          <div className="flex flex-wrap items-center justify-between gap-2">
            {guest.kind === "qemu" ? (
              <label className="inline-flex cursor-pointer items-center gap-2 text-xs text-ink">
                <input
                  type="checkbox"
                  checked={includeRam}
                  onChange={(e) => onIncludeRamChange(e.target.checked)}
                  className="h-3.5 w-3.5 rounded border-line accent-accent"
                />
                <span>{copy.snapshotIncludeRam}</span>
              </label>
            ) : (
              <span />
            )}
            <Button type="submit" variant="primary" size="small" disabled={!snapName.trim()}>
              {copy.snapshotCreateBtn}
            </Button>
          </div>
        </form>
      )}

      {error ? (
        <p role="alert" className="rounded-md bg-danger-soft px-3 py-2 text-xs text-danger-ink">
          {error}
        </p>
      ) : null}

      <div className="space-y-2" data-testid="proxmox-snapshots-list">
        <div className="flex items-center justify-between">
          <h3 className="text-xs font-semibold text-muted">{copy.snapshotsTitle}</h3>
          <span className="font-mono text-[11px] text-muted">{snapshots.length}</span>
        </div>
        {loading ? (
          <p className="rounded-lg border border-line bg-panel px-4 py-4 text-center text-xs text-muted">
            {copy.snapshotsLoading}
          </p>
        ) : snapshots.length === 0 ? (
          <p className="rounded-lg border border-line bg-panel px-4 py-4 text-center text-xs text-muted">
            {copy.snapshotsEmpty}
          </p>
        ) : (
          <div className="divide-y divide-line rounded-lg border border-line bg-panel">
            {snapshots.map((snap) => {
              const mutableSnap = canMutate && !snap.is_current && snap.name !== "current"
              return (
                <div
                  key={snap.name}
                  className="flex flex-wrap items-center justify-between gap-2 px-3.5 py-2.5"
                >
                  <div className="min-w-0 space-y-0.5">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="font-mono text-xs font-semibold text-ink">{snap.name}</span>
                      {snap.vmstate ? <Badge tone="info">{copy.snapshotVmStateBadge}</Badge> : null}
                      {snap.parent ? (
                        <span className="font-mono text-[11px] text-muted">
                          ← {snap.parent}
                        </span>
                      ) : null}
                    </div>
                    {snap.description ? (
                      <p className="truncate text-xs text-muted">{snap.description}</p>
                    ) : null}
                    <div className="text-[11px] text-muted">
                      {snap.snaptime ? <RelativeTime value={snap.snaptime * 1000} /> : "—"}
                    </div>
                  </div>
                  {mutableSnap ? (
                    <div className="flex items-center gap-1.5">
                      <Button
                        type="button"
                        variant="secondary"
                        size="small"
                        onClick={() => onRollbackSnapshot(snap.name)}
                      >
                        <RotateCcw className="mr-1 h-3 w-3" aria-hidden="true" />
                        {copy.snapshotRollbackBtn}
                      </Button>
                      <Button
                        type="button"
                        variant="secondary"
                        size="small"
                        onClick={() => onDeleteSnapshot(snap.name)}
                        className="text-danger-ink hover:bg-danger-soft"
                      >
                        <Trash2 className="mr-1 h-3 w-3" aria-hidden="true" />
                        {copy.snapshotDeleteBtn}
                      </Button>
                    </div>
                  ) : null}
                </div>
              )
            })}
          </div>
        )}
      </div>
    </div>
  )
}
