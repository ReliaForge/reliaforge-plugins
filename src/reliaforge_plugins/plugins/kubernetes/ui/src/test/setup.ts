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
  healthy: { en: "Healthy", zh: "健康" },
  progressing: { en: "Progressing", zh: "发布中" },
  degraded: { en: "Degraded", zh: "降级" },
  running: { en: "Running", zh: "运行中" },
  succeeded: { en: "Succeeded", zh: "成功" },
  pending: { en: "Pending", zh: "等待中" },
  failed: { en: "Failed", zh: "失败" },
  warning: { en: "Warning", zh: "警告" },
  normal: { en: "Normal", zh: "正常" },
  online: { en: "Online", zh: "在线" },
  error: { en: "Error", zh: "异常" },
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
  inline?: Array<{ id: string; label: string; onClick: () => void; disabled?: boolean }>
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
                  columns.map((c) => createElement("td", { key: c.id }, c.cell(row))),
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
  StatGrid: ({ children, ...rest }: { children?: ReactNode; [k: string]: unknown }) =>
    createElement("div", rest, children),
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
  Sparkline: ({ label }: { label?: string }) => createElement("svg", { role: label ? "img" : undefined, "aria-label": label }),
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
      argocdManagedWarning?: string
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
      request.warningBanner ? createElement("p", null, request.warningBanner) : null,
      request.argocdManagedWarning ? createElement("p", null, request.argocdManagedWarning) : null,
      createElement("button", { type: "button", onClick: onCancel }, request.cancelButtonLabel ?? "Cancel"),
      createElement("button", { type: "button", onClick: onConfirm }, request.confirmButtonLabel ?? "Confirm"),
    )
  },
  LogViewer: ({
    lines = [],
    streamUrl,
    parseLine,
    title,
  }: {
    lines?: Array<{ id?: string; source?: string; message: string }>
    streamUrl?: string
    parseLine?: (ev: MessageEvent<string>) => { source?: string; message: string } | null
    title?: string
  }) => {
    const sample = parseLine
      ? parseLine({ data: JSON.stringify({ source: "alpha", line: "parsed-sse-line" }) } as MessageEvent<string>)
      : null
    return createElement(
      "section",
      { "data-testid": "log-viewer", "data-stream-url": streamUrl ?? "" },
      title ? createElement("h3", null, title) : null,
      sample
        ? createElement(
            "span",
            { "data-testid": "parsed-sse-sample", "data-sample-source": sample.source ?? "" },
            sample.message,
          )
        : null,
      lines.map((l, i) =>
        createElement(
          "div",
          { key: l.id ?? i },
          l.source ? createElement("span", { "data-testid": "log-line-source" }, l.source) : null,
          l.message,
        ),
      ),
    )
  },
  TargetSwitcher: ({
    targets,
    value,
    onChange,
    label,
  }: {
    targets: Array<{ id: string; label: string; status?: string; meta?: string }>
    value: string
    onChange: (id: string) => void
    label?: string
  }) =>
    createElement(
      "div",
      { "data-testid": "target-switcher" },
      createElement(
        "select",
        {
          "aria-label": label ?? "Cluster",
          value,
          onChange: (e: React.ChangeEvent<HTMLSelectElement>) => onChange(e.target.value),
        },
        targets.map((t) =>
          createElement(
            "option",
            { key: t.id, value: t.id },
            t.meta ? `${t.label} (${t.meta})` : t.label,
          ),
        ),
      ),
    ),
  TerminalPane: ({ connection, title }: { connection: { wsUrl: string } | null; title?: string }) =>
    createElement("section", { "data-testid": "terminal-pane", "data-ws-url": connection?.wsUrl ?? "" }, title ?? "Terminal"),
  PluginLink: ({
    to,
    pluginId = "kubernetes",
    children,
    ...rest
  }: {
    to: string
    pluginId?: string
    children?: ReactNode
    [k: string]: unknown
  }) => {
    const raw = to.trim()
    const match = raw.match(/[?#]/)
    const pathPart = match && match.index !== undefined ? raw.slice(0, match.index) : raw
    const suffix = match && match.index !== undefined ? raw.slice(match.index) : ""
    const trimmed = pathPart.replace(/^\/+|\/+$/g, "")
    const base = trimmed ? `/p/${pluginId}/${trimmed}` : `/p/${pluginId}`
    const href = `${base}${suffix}`
    return createElement("a", { href, ...rest }, children)
  },
  apiFetch: (path: string, options?: ApiFetchOptions) => testSdkState.apiFetch(path, options),
  createEventSource: () => ({ close: () => undefined }) as unknown as EventSource,
  createWebSocketUrl: (path: string) => testSdkState.createWebSocketUrl(path),
  useLocale: () => ({
    locale: testSdkState.locale,
    pathFor: (p: string) => (p.startsWith("/") ? p : `/${p}`),
  }),
  usePluginPath: () => (sub = "") => `/p/kubernetes/${sub}`,
}

Object.defineProperty(globalThis, "__RELIAFORGE_HOST__", {
  value: { sdkVersion: SDK_VERSION, modules: { "@reliaforge/plugin-sdk": sdkModule } },
  configurable: true,
})
