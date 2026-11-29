import type { ArgoApplication, ArgoResource } from "./types"

const HEX_SHA_RE = /^[0-9a-f]{7,40}$/i

export const STATELESS_RESOURCE_KINDS = new Set([
  "configmap",
  "namespace",
  "networkpolicy",
  "secret",
  "serviceaccount",
  "role",
  "clusterrole",
  "rolebinding",
  "clusterrolebinding",
  "limitrange",
  "resourcequota",
  "poddisruptionbudget",
  "endpoints",
  "endpointslice",
])

export function shortRevision(revision: string | undefined): string {
  const cleaned = (revision ?? "").trim()
  return cleaned ? cleaned.slice(0, 8) : "—"
}

export function buildCommitUrl(
  repoUrl: string | undefined,
  revision: string | undefined,
): string | null {
  const repo = (repoUrl ?? "").trim()
  const rev = (revision ?? "").trim()
  if (!repo || !rev || !HEX_SHA_RE.test(rev)) return null
  if (!/^https?:\/\//i.test(repo)) return null
  const base = repo.replace(/\/+$/, "").replace(/\.git$/i, "").replace(/\/+$/, "")
  if (!base) return null
  return `${base}/commit/${rev}`
}

export function appAttentionRank(app: ArgoApplication): number {
  const health = app.health_status.trim().toLowerCase()
  const sync = app.sync_status.trim().toLowerCase()
  if (health === "degraded") return sync !== "synced" ? 0 : 1
  if (health === "missing") return 2
  if (health === "unknown") return 3
  if (sync !== "synced") return 4
  if (health === "progressing") return 5
  if (health === "suspended") return 6
  return 7
}

export function isNeutralResourceHealth(resource: ArgoResource): boolean {
  const healthNorm = (resource.health ?? "").trim().toLowerCase()
  if (!healthNorm) return true
  return healthNorm === "unknown" && STATELESS_RESOURCE_KINDS.has(resource.kind.trim().toLowerCase())
}

export function buildK8sJumpTarget(resource: ArgoResource): string | null {
  const ns = encodeURIComponent(resource.namespace)
  const q = encodeURIComponent(resource.name)
  if (resource.kind === "Pod") {
    return `?tab=pods&ns=${ns}&q=${q}&pod=${q}`
  }
  if (
    resource.kind === "Job" ||
    resource.kind === "CronJob" ||
    resource.kind === "Deployment" ||
    resource.kind === "StatefulSet" ||
    resource.kind === "DaemonSet" ||
    resource.kind === "ReplicaSet"
  ) {
    return `?tab=pods&ns=${ns}&q=${q}`
  }
  if (
    resource.kind === "Service" ||
    resource.kind === "HTTPRoute" ||
    resource.kind === "PersistentVolumeClaim"
  ) {
    return `?tab=network&ns=${ns}&q=${q}`
  }
  return null
}
