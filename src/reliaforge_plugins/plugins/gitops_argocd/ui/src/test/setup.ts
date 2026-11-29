import "@testing-library/jest-dom/vitest"
import { createElement, useState, type ReactNode } from "react"
import {
  HOST_MODULE_EXPORTS,
  SDK_VERSION,
  type ApiFetchOptions,
  type RowActionItem,
  type RowActionMenuEntry,
} from "@reliaforge/plugin-sdk"

export interface MockSdkState {
  locale: "en" | "zh"
  apiFetch: (path: string, options?: ApiFetchOptions) => Promise<unknown>
  createEventSource: (path: string, init?: EventSourceInit) => EventSource
  createWebSocketUrl: (path: string) => string
}

const defaultState: MockSdkState = {
  locale: "en",
  apiFetch: async (path: string) => {
    throw new Error(`Unexpected apiFetch in test: ${path}`)
  },
  createEventSource: (path: string) => ({ url: path, close: () => undefined }) as unknown as EventSource,
  createWebSocketUrl: (path: string) => `ws://127.0.0.1/api/v1${path}`,
}

export const testSdkState: MockSdkState = { ...defaultState }

export function resetTestSdk(overrides: Partial<MockSdkState> = {}): void {
  testSdkState.locale = overrides.locale ?? "en"
  testSdkState.apiFetch = overrides.apiFetch ?? defaultState.apiFetch
  testSdkState.createEventSource = overrides.createEventSource ?? defaultState.createEventSource
  testSdkState.createWebSocketUrl = overrides.createWebSocketUrl ?? defaultState.createWebSocketUrl
}

const STATUS_LABELS: Record<string, { en: string; zh: string }> = {
  healthy: { en: "Healthy", zh: "健康" },
  progressing: { en: "Progressing", zh: "发布中" },
  degraded: { en: "Degraded", zh: "降级" },
  synced: { en: "Synced", zh: "已同步" },
  outofsync: { en: "OutOfSync", zh: "未同步" },
  unknown: { en: "Unknown", zh: "未知" },
}

const sdkModule = {
  SDK_VERSION,
  HOST_MODULE_EXPORTS,
  Card: ({ children, ...rest }: { children?: ReactNode; [k: string]: unknown }) =>
    createElement("div", rest, children),
  CardHeader: ({ children, ...rest }: { children?: ReactNode; [k: string]: unknown }) =>
    createElement("div", rest, children),
  CardContent: ({ children, ...rest }: { children?: ReactNode; [k: string]: unknown }) =>
    createElement("div", rest, children),
  Button: ({ children, ...rest }: { children?: ReactNode; [k: string]: unknown }) =>
    createElement("button", rest, children),
  Badge: ({ children, tone, ...rest }: { children?: ReactNode; tone?: string; [k: string]: unknown }) =>
    createElement("span", { "data-tone": tone, ...rest }, children),
  StatePanel: ({
    kind,
    title,
    description,
    onRetry,
    action,
  }: {
    kind: string
    title: string
    description?: string
    onRetry?: () => void
    action?: ReactNode
  }) =>
    createElement(
      "div",
      { "data-testid": `${kind}-state` },
      createElement("h2", null, title),
      description ? createElement("p", null, description) : null,
      onRetry ? createElement("button", { type: "button", onClick: onRetry }, "Retry") : null,
      action ?? null,
    ),
  PageHeader: ({
    title,
    meta,
    actions,
    description,
  }: {
    title: ReactNode
    meta?: ReactNode
    actions?: ReactNode
    description?: string
  }) =>
    createElement(
      "header",
      null,
      createElement("h1", null, title),
      meta ? createElement("div", { "data-testid": "page-header-meta" }, meta) : null,
      description ? createElement("p", null, description) : null,
      actions ? createElement("div", null, actions) : null,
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
    columns: Array<{ id: string; header: ReactNode; accessor?: (r: T) => unknown; cell: (r: T) => ReactNode }>
    rows: T[]
    rowKey: (r: T) => string
    toolbar?: ReactNode
    searchable?: boolean
    searchPlaceholder?: string
    emptyTitle?: string
    emptyText?: string
    onRowClick?: (r: T) => void
    "data-testid"?: string
  }) => {
    const [query, setQuery] = useState("")
    const trimmed = query.trim().toLowerCase()
    const visible = trimmed
      ? rows.filter((row) =>
          columns.some((c) => {
            const raw = c.accessor?.(row)
            return raw !== null && raw !== undefined && String(raw).toLowerCase().includes(trimmed)
          }),
        )
      : rows

    return createElement(
      "div",
      { "data-testid": `${testId}-wrapper` },
      searchable || toolbar
        ? createElement(
            "div",
            { "data-testid": `${testId}-toolbar` },
            searchable
              ? createElement("input", {
                  type: "search",
                  value: query,
                  placeholder: searchPlaceholder ?? "Filter rows...",
                  "aria-label": searchPlaceholder ?? "Filter rows...",
                  onChange: (e: React.ChangeEvent<HTMLInputElement>) => setQuery(e.target.value),
                })
              : null,
            toolbar ?? null,
          )
        : null,
      visible.length === 0
        ? createElement("div", { "data-testid": `${testId}-empty` }, emptyText ?? emptyTitle ?? "Empty")
        : createElement(
            "table",
            { "data-testid": testId },
            createElement(
              "thead",
              null,
              createElement(
                "tr",
                null,
                columns.map((c) => createElement("th", { key: c.id }, c.header)),
              ),
            ),
            createElement(
              "tbody",
              null,
              visible.map((row) =>
                createElement(
                  "tr",
                  {
                    key: rowKey(row),
                    onClick: onRowClick ? () => onRowClick(row) : undefined,
                  },
                  columns.map((c) => createElement("td", { key: c.id }, c.cell(row))),
                ),
              ),
            ),
          ),
    )
  },
  Sheet: ({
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
  }) => {
    if (!open) return null
    return createElement(
      "div",
      { role: "dialog", "data-testid": testId },
      createElement("h2", null, title),
      meta ?? null,
      actions ?? null,
      createElement(
        "button",
        { type: "button", onClick: onClose, "aria-label": testSdkState.locale === "zh" ? "关闭" : "Close" },
        testSdkState.locale === "zh" ? "关闭" : "Close",
      ),
      children,
    )
  },
  RowActions: ({
    inline = [],
    menu = [],
    menuLabel,
  }: {
    inline?: RowActionItem[]
    menu?: RowActionMenuEntry[]
    menuLabel?: string
  }) => {
    const [open, setOpen] = useState(false)
    const hasMenu = menu.some((entry) => entry !== "separator")
    return createElement(
      "div",
      { "data-testid": "row-actions", onClick: (e: React.MouseEvent) => e.stopPropagation() },
      inline.slice(0, 2).map((item) =>
        createElement(
          "button",
          {
            key: item.id,
            type: "button",
            disabled: item.disabled,
            title: item.title ?? item.label,
            "aria-label": item.label,
            onClick: (e: React.MouseEvent) => {
              e.stopPropagation()
              item.onClick()
            },
          },
          item.icon ?? item.label,
        ),
      ),
      hasMenu
        ? createElement(
            "button",
            {
              type: "button",
              "aria-label": menuLabel ?? "More actions",
              onClick: (e: React.MouseEvent) => {
                e.stopPropagation()
                setOpen((prev) => !prev)
              },
            },
            "...",
          )
        : null,
      open
        ? createElement(
            "div",
            { role: "menu", onClick: (e: React.MouseEvent) => e.stopPropagation() },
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
                      title: entry.title,
                      onClick: (e: React.MouseEvent) => {
                        e.stopPropagation()
                        setOpen(false)
                        entry.onClick()
                      },
                    },
                    entry.label,
                  ),
            ),
          )
        : null,
    )
  },
  Status: ({
    value,
    label,
    tone,
  }: {
    value: string
    label?: string
    tone?: string
  }) => {
    const spec = STATUS_LABELS[value.trim().toLowerCase()]
    const resolvedLabel = label ?? (spec ? spec[testSdkState.locale] : value)
    return createElement("span", { "data-status": value, "data-tone": tone }, resolvedLabel)
  },
  StatusBadge: ({ value, label, tone }: { value: string; label?: string; tone?: string }) =>
    createElement("span", { "data-status": value, "data-tone": tone }, label ?? value),
  StatusDot: ({ value, label, tone }: { value: string; label?: string; tone?: string }) =>
    createElement("span", { "data-status": value, "data-tone": tone }, label ?? value),
  RelativeTime: ({ value }: { value: string | number | Date | null | undefined }) =>
    createElement("time", { dateTime: value ? String(value) : undefined }, value ? String(value) : "—"),
  StatGrid: ({ children, ...rest }: { children?: ReactNode; [k: string]: unknown }) =>
    createElement("div", rest, children),
  StatTile: ({
    label,
    value,
    meta,
    detail,
    chart,
    tone,
  }: {
    label: ReactNode
    value: ReactNode
    meta?: ReactNode
    detail?: ReactNode
    chart?: ReactNode
    tone?: string
  }) =>
    createElement(
      "div",
      { "data-testid": "stat-tile", "data-tone": tone ?? "default" },
      createElement("span", null, label),
      meta ?? null,
      createElement("div", null, value),
      chart ?? null,
      detail ? createElement("div", null, detail) : null,
    ),
  Sparkline: ({ label, values }: { label?: string; values: number[] }) =>
    createElement("svg", { role: label ? "img" : undefined, "aria-label": label, "data-points": values.length }),
  ConfirmActionDialog: ({
    open,
    request,
    pending,
    error,
    onConfirm,
    onCancel,
  }: {
    open: boolean
    request: {
      title: string
      description: string
      targetValue: string
      warningBanner?: string
      confirmButtonLabel?: string
      cancelButtonLabel?: string
    } | null
    pending?: boolean
    error?: string | null
    onConfirm: () => void
    onCancel: () => void
  }) => {
    if (!open || !request) return null
    return createElement(
      "div",
      { role: "dialog", "data-testid": "confirm-action-dialog" },
      createElement("h2", null, request.title),
      createElement("p", null, request.description),
      request.warningBanner ? createElement("p", { "data-testid": "confirm-warning-banner" }, request.warningBanner) : null,
      createElement("span", null, request.targetValue),
      error ? createElement("p", { role: "alert" }, error) : null,
      createElement("button", { type: "button", disabled: pending, onClick: onCancel }, request.cancelButtonLabel ?? "Cancel"),
      createElement("button", { type: "button", disabled: pending, onClick: onConfirm }, request.confirmButtonLabel ?? "Confirm"),
    )
  },
  LogViewer: () => null,
  TerminalPane: () => null,
  CodeDiffViewer: ({
    unifiedDiff,
    oldValue,
    newValue,
    title,
    emptyText,
    ...rest
  }: {
    unifiedDiff?: string
    oldValue?: string
    newValue?: string
    title?: string
    emptyText?: string
    [k: string]: unknown
  }) => {
    const content =
      unifiedDiff ??
      (oldValue !== undefined || newValue !== undefined ? `${oldValue ?? ""}\n${newValue ?? ""}` : "")
    return createElement(
      "div",
      { "data-testid": "code-diff-viewer", ...rest },
      title ? createElement("div", { "data-testid": "code-diff-title" }, title) : null,
      content.trim()
        ? createElement("pre", { "data-testid": "code-diff-content" }, content)
        : createElement("div", { "data-testid": "code-diff-empty" }, emptyText ?? "No diff"),
    )
  },
  PluginLink: ({ to, pluginId = "gitops_argocd", children, ...rest }: { to: string; pluginId?: string; children?: ReactNode; [k: string]: unknown }) => {
    const suffix = to.startsWith("?") || to.startsWith("#") ? to : to ? `/${to.replace(/^\/+/, "")}` : ""
    return createElement("a", { href: `/p/${pluginId}${suffix}`, ...rest }, children)
  },
  apiFetch: (path: string, options?: ApiFetchOptions) => testSdkState.apiFetch(path, options),
  createEventSource: (path: string, init?: EventSourceInit) => testSdkState.createEventSource(path, init),
  createWebSocketUrl: (path: string) => testSdkState.createWebSocketUrl(path),
  useLocale: () => ({
    locale: testSdkState.locale,
    pathFor: (p: string) => p,
  }),
  usePluginPath: (pluginId = "gitops_argocd") => (sub = "") => `/p/${pluginId}${sub ? `/${sub}` : ""}`,
}

Object.defineProperty(globalThis, "__RELIAFORGE_HOST__", {
  value: {
    sdkVersion: SDK_VERSION,
    modules: {
      "@reliaforge/plugin-sdk": sdkModule,
    },
  },
  configurable: true,
})
