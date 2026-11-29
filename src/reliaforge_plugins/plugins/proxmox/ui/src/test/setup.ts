import "@testing-library/jest-dom/vitest"
import { createElement, useEffect, useState, type ReactNode } from "react"
import { createPortal } from "react-dom"
import { HOST_MODULE_EXPORTS, SDK_VERSION, type ApiFetchOptions } from "@reliaforge/plugin-sdk"

export interface MockSdkState {
  locale: "en" | "zh"
  apiFetch: (path: string, options?: ApiFetchOptions) => Promise<unknown>
  createWebSocketUrl: (path: string) => string
}

const defaultState: MockSdkState = {
  locale: "en",
  apiFetch: async (path: string) => {
    throw new Error(`Unexpected apiFetch in test: ${path}`)
  },
  createWebSocketUrl: (path: string) => `ws://127.0.0.1/api/v1${path}`,
}

export const testSdkState: MockSdkState = { ...defaultState }

export function resetTestSdk(overrides: Partial<MockSdkState> = {}): void {
  testSdkState.locale = overrides.locale ?? "en"
  testSdkState.apiFetch = overrides.apiFetch ?? defaultState.apiFetch
  testSdkState.createWebSocketUrl = overrides.createWebSocketUrl ?? defaultState.createWebSocketUrl
}

const STATUS_LABELS: Record<string, { en: string; zh: string }> = {
  running: { en: "Running", zh: "运行中" },
  online: { en: "Online", zh: "在线" },
  stopped: { en: "Stopped", zh: "已停止" },
  offline: { en: "Offline", zh: "离线" },
  ok: { en: "OK", zh: "正常" },
  error: { en: "Error", zh: "异常" },
  warning: { en: "Warning", zh: "警告" },
}

function MockStatus({ value, label, ...rest }: { value: string; label?: string; [k: string]: unknown }) {
  const spec = STATUS_LABELS[value.trim().toLowerCase()]
  const text = label ?? (spec ? spec[testSdkState.locale] : value)
  return createElement("span", { "data-status": value, ...rest }, text)
}

function MockSheet({
  open,
  onClose,
  title,
  meta,
  actions,
  children,
  "data-testid": testId = "sheet",
}: {
  open: boolean
  onClose: () => void
  title: ReactNode
  meta?: ReactNode
  actions?: ReactNode
  children: ReactNode
  "data-testid"?: string
}) {
  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose()
    }
    window.addEventListener("keydown", onKey)
    return () => window.removeEventListener("keydown", onKey)
  }, [onClose, open])

  if (!open || typeof document === "undefined") return null
  return createPortal(
    createElement(
      "div",
      { role: "dialog", "aria-modal": "true", "data-testid": testId },
      createElement("h2", null, title),
      meta ? createElement("div", null, meta) : null,
      actions ?? null,
      createElement("button", { type: "button", onClick: onClose, "aria-label": "Close" }, "Close"),
      children,
    ),
    document.body,
  )
}

function MockRowActions({
  inline = [],
  menu = [],
  menuLabel = "More actions",
}: {
  inline?: Array<{ id: string; label: string; onClick: () => void; disabled?: boolean; title?: string }>
  menu?: Array<{ id: string; label: string; onClick: () => void; disabled?: boolean; tone?: string } | "separator">
  menuLabel?: string
}) {
  const [open, setOpen] = useState(false)
  const hasMenu = menu.some((item) => item !== "separator")
  return createElement(
    "div",
    { onClick: (e: React.MouseEvent) => e.stopPropagation() },
    inline.slice(0, 2).map((item) =>
      createElement(
        "button",
        { key: item.id, type: "button", disabled: item.disabled, "aria-label": item.label, onClick: item.onClick },
        item.label,
      ),
    ),
    hasMenu
      ? createElement(
          "button",
          { type: "button", "aria-label": menuLabel, onClick: () => setOpen((v) => !v) },
          menuLabel,
        )
      : null,
    open
      ? createPortal(
          createElement(
            "div",
            { role: "menu", "data-testid": "row-actions-menu" },
            menu.map((entry, idx) =>
              entry === "separator"
                ? createElement("div", { key: `sep-${idx}`, role: "separator" })
                : createElement(
                    "button",
                    {
                      key: entry.id,
                      type: "button",
                      role: "menuitem",
                      disabled: entry.disabled,
                      "data-tone": entry.tone,
                      onClick: () => {
                        setOpen(false)
                        entry.onClick()
                      },
                    },
                    entry.label,
                  ),
            ),
          ),
          document.body,
        )
      : null,
  )
}

const sdkModule = {
  SDK_VERSION,
  HOST_MODULE_EXPORTS,
  Card: ({ children, ...rest }: { children?: ReactNode; [k: string]: unknown }) => createElement("div", rest, children),
  CardHeader: ({ children, ...rest }: { children?: ReactNode; [k: string]: unknown }) => createElement("div", rest, children),
  CardContent: ({ children, ...rest }: { children?: ReactNode; [k: string]: unknown }) => createElement("div", rest, children),
  Button: ({ children, ...rest }: { children?: ReactNode; [k: string]: unknown }) => createElement("button", rest, children),
  Badge: ({ children, tone, ...rest }: { children?: ReactNode; tone?: string; [k: string]: unknown }) =>
    createElement("span", { "data-tone": tone, ...rest }, children),
  StatePanel: ({ kind, title, description }: { kind: string; title: string; description?: string }) =>
    createElement(
      "div",
      { "data-testid": `${kind}-state` },
      createElement("h2", null, title),
      description ? createElement("p", null, description) : null,
    ),
  PageHeader: ({ title, meta, actions }: { title: ReactNode; meta?: ReactNode; actions?: ReactNode }) =>
    createElement(
      "header",
      null,
      createElement("h1", null, title),
      meta ? createElement("div", { "data-testid": "page-header-meta" }, meta) : null,
      actions ?? null,
    ),
  DataTable: <T,>({
    columns,
    rows,
    rowKey,
    toolbar,
    searchable,
    searchPlaceholder,
    emptyTitle,
    emptyText,
    onRowClick,
    "data-testid": testId = "data-table",
  }: {
    columns: Array<{ id: string; header: ReactNode; cell: (r: T) => ReactNode }>
    rows: T[]
    rowKey: (r: T) => string
    toolbar?: ReactNode
    searchable?: boolean
    searchPlaceholder?: string
    emptyTitle?: string
    emptyText?: string
    onRowClick?: (r: T) => void
    "data-testid"?: string
  }) =>
    createElement(
      "div",
      { "data-testid": testId },
      searchable || toolbar
        ? createElement(
            "div",
            { "data-testid": `${testId}-toolbar` },
            searchable ? createElement("input", { type: "search", placeholder: searchPlaceholder }) : null,
            toolbar ?? null,
          )
        : null,
      rows.length === 0
        ? createElement("div", { "data-testid": `${testId}-empty` }, emptyText ?? emptyTitle ?? "Empty")
        : createElement(
            "table",
            null,
            createElement(
              "tbody",
              null,
              rows.map((row) =>
                createElement(
                  "tr",
                  { key: rowKey(row), onClick: onRowClick ? () => onRowClick(row) : undefined },
                  columns.map((c) => createElement("td", { key: c.id, "data-col-id": c.id }, c.cell(row))),
                ),
              ),
            ),
          ),
    ),
  Sheet: MockSheet,
  RowActions: MockRowActions,
  Status: MockStatus,
  StatusBadge: MockStatus,
  StatusDot: MockStatus,
  RelativeTime: ({ value }: { value: string | number | Date | null | undefined }) =>
    createElement("time", { title: value ? String(value) : undefined }, value ? String(value) : "—"),
  StatGrid: ({
    children,
    columns,
    className,
    ...rest
  }: {
    children?: ReactNode
    columns?: number
    className?: string
    [k: string]: unknown
  }) => {
    const colClass =
      columns === 2
        ? "grid gap-3 grid-cols-1 sm:grid-cols-2"
        : columns === 3
          ? "grid gap-3 grid-cols-1 sm:grid-cols-3"
          : "grid gap-3"
    return createElement(
      "div",
      {
        "data-columns": columns !== undefined ? String(columns) : undefined,
        className: className ? `${colClass} ${className}` : colClass,
        ...rest,
      },
      children,
    )
  },
  StatTile: ({
    label,
    value,
    meta,
    detail,
    chart,
    ...rest
  }: {
    label: ReactNode
    value: ReactNode
    meta?: ReactNode
    detail?: ReactNode
    chart?: ReactNode
    [k: string]: unknown
  }) =>
    createElement(
      "div",
      rest,
      createElement("div", null, label, meta ?? null),
      createElement("div", null, value, chart ?? null),
      detail ? createElement("div", null, detail) : null,
    ),
  Sparkline: ({ label, values, min, max }: { label?: string; values: number[]; min?: number; max?: number }) =>
    createElement("svg", {
      role: label ? "img" : undefined,
      "aria-label": label,
      "data-points": values.length,
      "data-min": min !== undefined ? String(min) : undefined,
      "data-max": max !== undefined ? String(max) : undefined,
    }),
  ConfirmActionDialog: ({
    open,
    request,
    onConfirm,
    onCancel,
  }: {
    open: boolean
    request: {
      title: string
      description: string
      warningBanner?: string
      details?: Array<{ label: string; value: string }>
      confirmButtonLabel?: string
      cancelButtonLabel?: string
    } | null
    onConfirm: () => void
    onCancel: () => void
  }) => {
    if (!open || !request) return null
    return createElement(
      "div",
      { role: "dialog" },
      createElement("h2", null, request.title),
      createElement("p", null, request.description),
      request.warningBanner ? createElement("div", { role: "alert" }, request.warningBanner) : null,
      request.details
        ? request.details.map((d) => createElement("div", { key: d.label }, `${d.label}: ${d.value}`))
        : null,
      createElement("button", { type: "button", onClick: onCancel }, request.cancelButtonLabel ?? "Cancel"),
      createElement("button", { type: "button", onClick: onConfirm }, request.confirmButtonLabel ?? "Confirm"),
    )
  },
  LogViewer: ({ lines = [], title, error }: { lines?: Array<{ id?: string; message: string }>; title?: string; error?: string | null }) =>
    createElement(
      "section",
      { "data-testid": "log-viewer" },
      title ? createElement("h3", null, title) : null,
      error ? createElement("p", { role: "alert" }, error) : null,
      lines.map((l, i) => createElement("div", { key: l.id ?? i }, l.message)),
    ),
  TerminalPane: ({ connection, title }: { connection: { wsUrl: string } | null; title?: string }) =>
    createElement("section", { "data-testid": "terminal-pane", "data-ws-url": connection?.wsUrl ?? "" }, title ?? "Terminal"),
  PluginLink: ({ children }: { children?: ReactNode }) => createElement("a", null, children),
  apiFetch: (path: string, options?: ApiFetchOptions) => testSdkState.apiFetch(path, options),
  createEventSource: () => ({ close: () => undefined }) as unknown as EventSource,
  createWebSocketUrl: (path: string) => testSdkState.createWebSocketUrl(path),
  useLocale: () => ({
    locale: testSdkState.locale,
    pathFor: (p: string) => p,
  }),
  usePluginPath: () => (sub = "") => `/p/proxmox/${sub}`,
}

Object.defineProperty(globalThis, "__RELIAFORGE_HOST__", {
  value: { sdkVersion: SDK_VERSION, modules: { "@reliaforge/plugin-sdk": sdkModule } },
  configurable: true,
})
