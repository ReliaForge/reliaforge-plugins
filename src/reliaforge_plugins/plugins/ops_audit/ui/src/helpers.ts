import type { AuditEntry, AuditExportFormat, PluginDisplayNames } from "./types"

export interface AuditResourceLink {
  pluginId: string
  to: string
  kind: "resource" | "plugin"
}

const KNOWN_NAVIGABLE_PLUGINS = new Set([
  "infra_overview",
  "proxmox",
  "kubernetes",
  "docker_compose",
  "observability",
  "gitops_argocd",
  "edge_health",
  "storage_backup",
  "dns_cache_ops",
  "endpoint_triage",
  "backup_verify",
])

const PROXMOX_VMID_RE = /(?:^|\/)(?:lxc|qemu|vm)\/(\d+)(?:$|[/?#])/i
const NODE_ACTION_IDS = new Set(["cordon", "uncordon", "drain"])

function isNavigablePlugin(
  pluginId: string,
  catalog?: Record<string, PluginDisplayNames>,
): boolean {
  if (!pluginId || pluginId === "platform" || pluginId === "ops_audit") {
    return false
  }
  const entry = catalog?.[pluginId]
  if (entry) {
    return entry.uiMode !== "none"
  }
  return KNOWN_NAVIGABLE_PLUGINS.has(pluginId)
}

function readMetaString(metadata: Record<string, unknown>, key: string): string {
  const raw = metadata[key]
  return typeof raw === "string" ? raw.trim() : ""
}

function resolveProxmoxLink(entry: AuditEntry): AuditResourceLink {
  const target = entry.target.trim()
  const match = PROXMOX_VMID_RE.exec(target)
  const metaVmid = entry.metadata.vmid
  const vmid =
    match?.[1] ??
    (typeof metaVmid === "number" && Number.isInteger(metaVmid) && metaVmid > 0
      ? String(metaVmid)
      : typeof metaVmid === "string" && /^\d+$/.test(metaVmid.trim())
        ? metaVmid.trim()
        : "")

  if (vmid) {
    return {
      pluginId: "proxmox",
      to: `?vmid=${encodeURIComponent(vmid)}`,
      kind: "resource",
    }
  }
  const metaNode = readMetaString(entry.metadata, "node")
  const node = metaNode || (target && !/[\/\s]/.test(target) ? target : "")
  if (node) {
    return {
      pluginId: "proxmox",
      to: `?node=${encodeURIComponent(node)}`,
      kind: "resource",
    }
  }
  return { pluginId: "proxmox", to: "", kind: "plugin" }
}

function resolveKubernetesLink(entry: AuditEntry): AuditResourceLink {
  const target = entry.target.trim()
  if (NODE_ACTION_IDS.has(entry.action_id) || target.startsWith("node/")) {
    const node = target.replace(/^node\//, "").trim() || readMetaString(entry.metadata, "node")
    if (node) {
      return {
        pluginId: "kubernetes",
        to: `?tab=nodes&q=${encodeURIComponent(node)}`,
        kind: "resource",
      }
    }
  }

  const parts = target.split("/").filter(Boolean)
  if (parts.length === 3) {
    return {
      pluginId: "kubernetes",
      to: `?tab=workloads&ns=${encodeURIComponent(parts[1])}&q=${encodeURIComponent(parts[2])}`,
      kind: "resource",
    }
  }
  if (parts.length === 2) {
    return {
      pluginId: "kubernetes",
      to: `?tab=pods&ns=${encodeURIComponent(parts[0])}&q=${encodeURIComponent(parts[1])}`,
      kind: "resource",
    }
  }

  const metaNs = readMetaString(entry.metadata, "namespace")
  const metaPod = readMetaString(entry.metadata, "pod")
  if (metaNs && metaPod) {
    return {
      pluginId: "kubernetes",
      to: `?tab=pods&ns=${encodeURIComponent(metaNs)}&q=${encodeURIComponent(metaPod)}`,
      kind: "resource",
    }
  }
  if (metaNs) {
    return {
      pluginId: "kubernetes",
      to: `?tab=pods&ns=${encodeURIComponent(metaNs)}`,
      kind: "resource",
    }
  }
  return { pluginId: "kubernetes", to: "", kind: "plugin" }
}

export function resolveAuditResourceLink(
  entry: AuditEntry,
  catalog?: Record<string, PluginDisplayNames>,
): AuditResourceLink | null {
  if (entry.plugin_id === "platform") {
    const targetPlugin = readMetaString(entry.metadata, "target_plugin") || entry.target.trim()
    if (isNavigablePlugin(targetPlugin, catalog)) {
      return { pluginId: targetPlugin, to: "", kind: "plugin" }
    }
    return null
  }

  if (!isNavigablePlugin(entry.plugin_id, catalog)) {
    return null
  }

  if (entry.plugin_id === "proxmox") {
    return resolveProxmoxLink(entry)
  }
  if (entry.plugin_id === "kubernetes") {
    return resolveKubernetesLink(entry)
  }
  if (entry.plugin_id === "gitops_argocd") {
    const app = entry.target.trim()
    if (app && app !== "all") {
      return {
        pluginId: "gitops_argocd",
        to: `?app=${encodeURIComponent(app)}`,
        kind: "resource",
      }
    }
    return { pluginId: "gitops_argocd", to: "", kind: "plugin" }
  }
  if (entry.plugin_id === "observability") {
    return { pluginId: "observability", to: "?tab=alerts", kind: "resource" }
  }
  return { pluginId: entry.plugin_id, to: "", kind: "plugin" }
}

export function countCsvRecords(text: string): number {
  if (!text.trim()) return 0
  let records = 0
  let inQuotes = false
  let hasContentInRecord = false

  for (let i = 0; i < text.length; i += 1) {
    const ch = text[i]
    if (ch === '"') {
      hasContentInRecord = true
      if (inQuotes && text[i + 1] === '"') {
        i += 1
      } else {
        inQuotes = !inQuotes
      }
    } else if (ch === "\n" && !inQuotes) {
      if (hasContentInRecord) {
        records += 1
        hasContentInRecord = false
      }
    } else if (ch !== "\r") {
      hasContentInRecord = true
    }
  }
  if (hasContentInRecord) {
    records += 1
  }
  return Math.max(0, records - 1)
}

export function countExportedRecords(text: string, format: AuditExportFormat): number {
  if (format === "csv") {
    return countCsvRecords(text)
  }
  return text.split(/\r?\n/).filter((line) => line.trim().length > 0).length
}

export async function copyTextToClipboard(text: string): Promise<boolean> {
  if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text)
      return true
    } catch {
      // Fall back to execCommand below when clipboard permissions fail.
    }
  }
  if (typeof document === "undefined") {
    return false
  }
  const textarea = document.createElement("textarea")
  textarea.value = text
  textarea.setAttribute("readonly", "")
  textarea.style.position = "fixed"
  textarea.style.opacity = "0"
  document.body.appendChild(textarea)
  textarea.select()
  try {
    return document.execCommand("copy")
  } catch {
    return false
  } finally {
    document.body.removeChild(textarea)
  }
}
