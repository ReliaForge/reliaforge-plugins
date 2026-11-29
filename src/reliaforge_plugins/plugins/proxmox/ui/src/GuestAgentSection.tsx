import { Badge, Status } from "@reliaforge/plugin-sdk"
import { Cpu, HardDrive, Network } from "lucide-react"
import { formatBytes } from "./format"
import type { getProxmoxCopy } from "./i18n"
import type { ProxmoxGuestAgentResponse } from "./types"

type Copy = ReturnType<typeof getProxmoxCopy>

function fsBarTone(fraction: number): string {
  if (fraction >= 0.9) return "bg-danger"
  if (fraction >= 0.8) return "bg-warning"
  return "bg-accent"
}

export function GuestAgentSection({
  agentInfo,
  loading,
  error,
  copy,
}: {
  agentInfo: ProxmoxGuestAgentResponse | null
  loading: boolean
  error: string | null
  copy: Copy
}) {
  return (
    <section className="space-y-3 border-t border-line pt-3" data-testid="proxmox-guest-agent-panel">
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-1.5">
          <Cpu className="h-3.5 w-3.5 text-muted" aria-hidden="true" />
          <h3 className="text-xs font-semibold text-ink">{copy.agentHeading}</h3>
        </div>
        {agentInfo ? (
          <Status
            value={
              agentInfo.agent_running
                ? "online"
                : agentInfo.reason === "permission_denied"
                  ? "unknown"
                  : "offline"
            }
            variant="dot"
            label={
              agentInfo.agent_running
                ? copy.active
                : agentInfo.reason === "permission_denied"
                  ? copy.agentRestricted
                  : copy.inactive
            }
          />
        ) : null}
      </div>

      {loading && !agentInfo ? (
        <p className="text-xs text-muted">{copy.agentLoading}</p>
      ) : error ? (
        <p role="alert" className="rounded-md bg-danger-soft px-3 py-2 text-xs text-danger-ink">
          {error}
        </p>
      ) : agentInfo && !agentInfo.agent_running && agentInfo.reason === "permission_denied" ? (
        <div className="rounded-lg border border-line bg-panel-inset px-3.5 py-2.5 text-xs">
          <div className="font-medium text-ink">{copy.agentPermissionDenied}</div>
          <p className="mt-0.5 text-muted">{copy.agentPermissionDeniedHint}</p>
        </div>
      ) : agentInfo && !agentInfo.agent_running ? (
        <div className="rounded-lg border border-line bg-panel-inset px-3.5 py-2.5 text-xs">
          <div className="font-medium text-ink">{copy.agentNotRunning}</div>
          <p className="mt-0.5 text-muted">{copy.agentNotRunningHint}</p>
        </div>
      ) : agentInfo ? (
        <div className="space-y-3">
          <div className="space-y-1.5">
            <div className="flex items-center gap-1.5 text-[11px] font-medium text-muted">
              <Network className="h-3 w-3" aria-hidden="true" />
              <span>{copy.agentIpsLabel}</span>
            </div>
            {agentInfo.ip_addresses.length === 0 ? (
              <p className="text-xs text-muted">{copy.agentNoIps}</p>
            ) : (
              <div className="flex flex-wrap gap-1.5">
                {agentInfo.ip_addresses.map((ip) => (
                  <Badge key={ip} tone="info">
                    <span className="font-mono">{ip}</span>
                  </Badge>
                ))}
              </div>
            )}
            {agentInfo.interfaces.length > 0 ? (
              <div className="grid gap-1.5 pt-1 sm:grid-cols-2">
                {agentInfo.interfaces.map((iface) => (
                  <div
                    key={`${iface.name}-${iface.mac_address}`}
                    className="rounded-md border border-line bg-panel-inset px-2.5 py-1.5 text-[11px]"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono font-semibold text-ink">{iface.name}</span>
                      {iface.mac_address ? (
                        <span className="font-mono text-muted">{iface.mac_address}</span>
                      ) : null}
                    </div>
                    {iface.ip_addresses.length > 0 ? (
                      <div className="mt-0.5 truncate font-mono text-muted">
                        {iface.ip_addresses.join(", ")}
                      </div>
                    ) : null}
                  </div>
                ))}
              </div>
            ) : null}
          </div>

          <div className="space-y-1.5">
            <div className="flex items-center gap-1.5 text-[11px] font-medium text-muted">
              <HardDrive className="h-3 w-3" aria-hidden="true" />
              <span>{copy.agentFilesystemsLabel}</span>
            </div>
            {agentInfo.filesystems.length === 0 ? (
              <p className="text-xs text-muted">{copy.agentNoFilesystems}</p>
            ) : (
              <div className="grid gap-2 sm:grid-cols-2">
                {agentInfo.filesystems.map((fs) => {
                  const pct = Math.min(100, Math.max(0, fs.used_fraction * 100))
                  return (
                    <div
                      key={`${fs.name}-${fs.mountpoint}`}
                      className="space-y-1 rounded-md border border-line bg-panel-inset px-3 py-2"
                    >
                      <div className="flex items-center justify-between gap-2 text-xs">
                        <span className="truncate font-mono font-semibold text-ink">
                          {fs.mountpoint || fs.name}
                        </span>
                        <span className="shrink-0 font-mono text-[11px] text-muted">
                          {fs.fs_type}
                        </span>
                      </div>
                      <div className="h-1.5 w-full overflow-hidden rounded-sm bg-neutral-soft">
                        <div
                          className={`h-full transition-all ${fsBarTone(fs.used_fraction)}`}
                          style={{ width: `${pct.toFixed(1)}%` }}
                        />
                      </div>
                      <div className="flex items-center justify-between gap-2 text-[11px] tabular-nums text-muted">
                        <span>
                          {formatBytes(fs.used_bytes)} / {formatBytes(fs.total_bytes)}
                        </span>
                        <span>{pct.toFixed(0)}%</span>
                      </div>
                    </div>
                  )
                })}
              </div>
            )}
          </div>
        </div>
      ) : null}
    </section>
  )
}
