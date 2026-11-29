export function withTarget(path: string, target: string): string {
  const cleaned = target.trim()
  if (!cleaned) return path
  const separator = path.includes("?") ? "&" : "?"
  return `${path}${separator}target=${encodeURIComponent(cleaned)}`
}

export function formatGiB(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 GiB"
  return `${(bytes / 1024 ** 3).toFixed(1)} GiB`
}

export function formatBytesCompact(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B"
  const units = ["B", "KiB", "MiB", "GiB", "TiB"] as const
  let value = bytes
  let idx = 0
  while (value >= 1024 && idx < units.length - 1) {
    value /= 1024
    idx += 1
  }
  return `${idx === 0 ? value.toFixed(0) : value.toFixed(1)} ${units[idx]}`
}

export function ratioPct(used: number | null, cap: number): number | null {
  if (used === null || cap <= 0) return null
  return Math.max(0, Math.min(100, (used / cap) * 100))
}

export function barToneClass(pct: number | null): string {
  if (pct === null) return "bg-muted/30"
  if (pct >= 90) return "bg-danger"
  if (pct >= 80) return "bg-warning"
  return "bg-accent"
}

const DANGER_TERMINATION_REASONS = new Set([
  "OOMKilled",
  "Error",
  "CrashLoopBackOff",
  "ImagePullBackOff",
  "ErrImagePull",
  "DeadlineExceeded",
  "Evicted",
  "ContainerCannotRun",
  "StartError",
])

export function isDangerWaitingReason(reason: string | null | undefined): boolean {
  return Boolean(reason && DANGER_TERMINATION_REASONS.has(reason))
}

export function terminationBadgeTone(
  reason: string | null | undefined,
  exitCode: number | null | undefined,
): "danger" | "neutral" {
  if (reason && DANGER_TERMINATION_REASONS.has(reason)) {
    return "danger"
  }
  if (exitCode !== null && exitCode !== undefined) {
    return exitCode === 0 ? "neutral" : "danger"
  }
  return "neutral"
}

const YAML_RESERVED = /^(?:true|false|yes|no|on|off|y|n|null|~|\.inf|-\.inf|\+\.inf|\.nan)$/i
const YAML_NUMBER = /^[+-]?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?$|^0x[0-9a-fA-F]+$|^0o[0-7]+$/

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value)
}

function isEmptyCollection(value: unknown): boolean {
  if (Array.isArray(value)) return value.length === 0
  if (isPlainObject(value)) return Object.keys(value).length === 0
  return false
}

function isScalar(value: unknown): boolean {
  return value === null || value === undefined || typeof value !== "object"
}

function needsYamlQuotes(text: string): boolean {
  if (!text || text !== text.trim()) return true
  if (YAML_RESERVED.test(text) || YAML_NUMBER.test(text)) return true
  if (/[\x00-\x1f\x7f]/.test(text)) return true
  if (/^[&*!|>%@`[\]{}#\-?:,'"]/.test(text)) return true
  return text.includes(": ") || text.includes(" #") || text.endsWith(":")
}

function formatYamlScalar(value: unknown): string {
  if (value === null || value === undefined) return "null"
  if (typeof value === "boolean") return value ? "true" : "false"
  if (typeof value === "number") return Number.isFinite(value) ? String(value) : "null"
  const text = String(value)
  if (!needsYamlQuotes(text)) return text
  if (/[\x00-\x1f\x7f]/.test(text) || text.includes("'")) {
    return JSON.stringify(text)
  }
  return `'${text}'`
}

function formatYamlKey(key: string): string {
  if (!key || needsYamlQuotes(key) || /[:\s[\]{},]/.test(key)) {
    return JSON.stringify(key)
  }
  return key
}

function appendMultilineLines(lines: string[], prefix: string, text: string, blockIndent: number): void {
  const normalized = text.replace(/\r\n/g, "\n")
  const hasTrailing = normalized.endsWith("\n")
  const body = hasTrailing ? normalized.slice(0, -1) : normalized
  lines.push(`${prefix}${hasTrailing ? "|" : "|-"}`)
  const pad = " ".repeat(blockIndent)
  for (const line of body.split("\n")) {
    lines.push(line ? `${pad}${line}` : "")
  }
}

function serializeYamlNode(value: unknown, indent: number, lines: string[], depth: number): void {
  const pad = " ".repeat(indent)
  if (depth > 32) {
    lines.push(`${pad}${JSON.stringify(value)}`)
    return
  }
  if (Array.isArray(value)) {
    if (value.length === 0) {
      lines.push(`${pad}[]`)
      return
    }
    for (const item of value) {
      if (typeof item === "string" && item.includes("\n")) {
        appendMultilineLines(lines, `${pad}- `, item, indent + 2)
      } else if (isScalar(item) || isEmptyCollection(item)) {
        const rendered = Array.isArray(item) ? "[]" : isPlainObject(item) ? "{}" : formatYamlScalar(item)
        lines.push(`${pad}- ${rendered}`)
      } else if (Array.isArray(item)) {
        lines.push(`${pad}-`)
        serializeYamlNode(item, indent + 2, lines, depth + 1)
      } else if (isPlainObject(item)) {
        const entries = Object.entries(item)
        const [firstKey, firstVal] = entries[0]
        const fk = formatYamlKey(firstKey)
        if (typeof firstVal === "string" && firstVal.includes("\n")) {
          appendMultilineLines(lines, `${pad}- ${fk}: `, firstVal, indent + 4)
        } else if (isScalar(firstVal) || isEmptyCollection(firstVal)) {
          const rendered = Array.isArray(firstVal)
            ? "[]"
            : isPlainObject(firstVal)
              ? "{}"
              : formatYamlScalar(firstVal)
          lines.push(`${pad}- ${fk}: ${rendered}`)
        } else {
          lines.push(`${pad}- ${fk}:`)
          serializeYamlNode(firstVal, indent + 4, lines, depth + 1)
        }
        if (entries.length > 1) {
          serializeYamlEntries(entries.slice(1), indent + 2, lines, depth + 1)
        }
      }
    }
    return
  }
  if (isPlainObject(value)) {
    const entries = Object.entries(value)
    if (entries.length === 0) {
      lines.push(`${pad}{}`)
      return
    }
    serializeYamlEntries(entries, indent, lines, depth)
    return
  }
  lines.push(`${pad}${formatYamlScalar(value)}`)
}

function serializeYamlEntries(
  entries: Array<[string, unknown]>,
  indent: number,
  lines: string[],
  depth: number,
): void {
  const pad = " ".repeat(indent)
  for (const [key, val] of entries) {
    const k = formatYamlKey(key)
    if (typeof val === "string" && val.includes("\n")) {
      appendMultilineLines(lines, `${pad}${k}: `, val, indent + 2)
    } else if (isScalar(val)) {
      lines.push(`${pad}${k}: ${formatYamlScalar(val)}`)
    } else if (Array.isArray(val) && val.length === 0) {
      lines.push(`${pad}${k}: []`)
    } else if (isPlainObject(val) && Object.keys(val).length === 0) {
      lines.push(`${pad}${k}: {}`)
    } else {
      lines.push(`${pad}${k}:`)
      serializeYamlNode(val, indent + 2, lines, depth + 1)
    }
  }
}

export function formatManifestYaml(value: unknown): string {
  if (isScalar(value)) {
    if (typeof value === "string" && value.includes("\n")) {
      const lines: string[] = []
      appendMultilineLines(lines, "", value, 2)
      return lines.join("\n")
    }
    return formatYamlScalar(value)
  }
  if (Array.isArray(value) && value.length === 0) return "[]"
  if (isPlainObject(value) && Object.keys(value).length === 0) return "{}"
  const lines: string[] = []
  serializeYamlNode(value, 0, lines, 0)
  return lines.join("\n")
}
