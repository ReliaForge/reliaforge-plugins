import { Button } from "@reliaforge/plugin-sdk"
import { Check, Copy, Download, Search, WrapText } from "lucide-react"
import { useMemo, useState } from "react"
import type { getProxmoxCopy } from "./i18n"

type Copy = ReturnType<typeof getProxmoxCopy>

export interface StaticLogEntry {
  id: string
  message: string
}

const LOG_LEVEL_PATTERN = /\b(FATAL|ERROR|ERR|CRIT|WARN(?:ING)?)\b/i

function lineToneClass(message: string): { row: string; text: string } {
  const match = LOG_LEVEL_PATTERN.exec(message)?.[1]?.toUpperCase()
  if (!match) return { row: "", text: "" }
  if (match === "WARN" || match === "WARNING") {
    return { row: "bg-warning-soft/35", text: "text-warning-ink" }
  }
  return { row: "bg-danger-soft/40", text: "text-danger-ink" }
}

function downloadLogText(text: string, fileName: string) {
  const blob = new Blob([text], { type: "text/plain;charset=utf-8" })
  const url = URL.createObjectURL(blob)
  const link = document.createElement("a")
  link.href = url
  link.download = fileName
  link.click()
  URL.revokeObjectURL(url)
}

export function StaticLogViewer({
  title,
  lines,
  loading,
  error,
  emptyMessage,
  downloadFileName,
  copy,
  "data-testid": testId = "log-viewer",
}: {
  title?: string
  lines: StaticLogEntry[]
  loading?: boolean
  error?: string | null
  emptyMessage?: string
  downloadFileName: string
  copy: Copy
  "data-testid"?: string
}) {
  const [filterText, setFilterText] = useState("")
  const [wrapLines, setWrapLines] = useState(true)
  const [copied, setCopied] = useState(false)

  const visibleLines = useMemo(() => {
    const query = filterText.trim().toLowerCase()
    if (!query) return lines
    return lines.filter((line) => line.message.toLowerCase().includes(query))
  }, [filterText, lines])

  const exportText = useMemo(
    () => visibleLines.map((line) => line.message).join("\n"),
    [visibleLines],
  )

  const canCopy =
    typeof navigator !== "undefined" && typeof navigator.clipboard?.writeText === "function"

  const handleCopy = async () => {
    const writeText = navigator?.clipboard?.writeText
    if (typeof writeText !== "function") return
    try {
      await writeText.call(navigator.clipboard, exportText)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1500)
    } catch {
      // Ignore clipboard permission errors in restricted contexts.
    }
  }

  return (
    <section
      className="overflow-hidden rounded-lg border border-line bg-panel shadow-panel"
      data-testid={testId}
    >
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line bg-panel px-3 py-2">
        <div className="flex items-center gap-2">
          {title ? <h3 className="text-xs font-semibold text-ink">{title}</h3> : null}
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          <div className="flex items-center gap-1.5 rounded-md border border-line bg-panel-inset px-2 py-1">
            <Search className="h-3.5 w-3.5 text-muted" aria-hidden="true" />
            <input
              type="search"
              value={filterText}
              onChange={(event) => setFilterText(event.target.value)}
              placeholder={copy.logFilterPlaceholder}
              aria-label={copy.logFilterPlaceholder}
              className="w-36 bg-transparent text-xs text-ink placeholder:text-muted focus:outline-none sm:w-48"
            />
          </div>
          <Button
            type="button"
            variant="secondary"
            size="small"
            aria-pressed={wrapLines}
            onClick={() => setWrapLines((w) => !w)}
          >
            <WrapText className="h-3.5 w-3.5" aria-hidden="true" />
            {copy.logWrap}
          </Button>
          <Button
            type="button"
            variant="secondary"
            size="small"
            disabled={!canCopy}
            onClick={() => void handleCopy()}
          >
            {copied ? (
              <Check className="h-3.5 w-3.5 text-accent" aria-hidden="true" />
            ) : (
              <Copy className="h-3.5 w-3.5" aria-hidden="true" />
            )}
            {copied ? copy.logCopied : copy.logCopy}
          </Button>
          <Button
            type="button"
            variant="secondary"
            size="small"
            onClick={() => downloadLogText(exportText, downloadFileName)}
          >
            <Download className="h-3.5 w-3.5" aria-hidden="true" />
            {copy.logDownload}
          </Button>
        </div>
      </div>

      {error ? (
        <p role="alert" className="border-b border-line bg-danger-soft px-3 py-2 text-xs text-danger-ink">
          {error}
        </p>
      ) : null}

      <div
        className={`max-h-[28rem] min-h-[12rem] overflow-y-auto bg-panel-inset px-3 py-2.5 font-mono text-xs leading-5 text-ink tabular-nums ${
          wrapLines ? "" : "overflow-x-auto"
        }`}
      >
        {loading && visibleLines.length === 0 ? (
          <p className="text-muted">{copy.logLoading}</p>
        ) : visibleLines.length === 0 ? (
          <p className="text-muted">{emptyMessage ?? copy.logEmpty}</p>
        ) : (
          visibleLines.map((line) => {
            const tone = lineToneClass(line.message)
            return (
              <div
                key={line.id}
                className={`rounded-sm px-1.5 py-0.5 ${
                  wrapLines ? "whitespace-pre-wrap break-words" : "whitespace-pre"
                } ${tone.row}`}
              >
                <span className={tone.text || undefined}>{line.message}</span>
              </div>
            )
          })
        )}
      </div>
    </section>
  )
}
