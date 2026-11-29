import "@testing-library/jest-dom/vitest"
import { createElement, type ReactNode } from "react"
import {
  HOST_MODULE_EXPORTS,
  SDK_VERSION,
  type ApiFetchOptions,
} from "@reliaforge/plugin-sdk"

export interface MockSdkState {
  locale: "en" | "zh"
  apiFetch: (path: string, options?: ApiFetchOptions) => Promise<unknown>
}

const defaultState: MockSdkState = {
  locale: "en",
  apiFetch: async (path: string) => {
    throw new Error(`Unexpected apiFetch in test: ${path}`)
  },
}

export const testSdkState: MockSdkState = { ...defaultState }

export function resetTestSdk(overrides: Partial<MockSdkState> = {}): void {
  testSdkState.locale = overrides.locale ?? "en"
  testSdkState.apiFetch = overrides.apiFetch ?? defaultState.apiFetch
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
  }: {
    kind: string
    title: string
    description?: string
    onRetry?: () => void
  }) =>
    createElement(
      "div",
      { "data-testid": `${kind}-state` },
      createElement("h2", null, title),
      description ? createElement("p", null, description) : null,
      onRetry ? createElement("button", { type: "button", onClick: onRetry }, "Retry") : null,
    ),
  PageHeader: ({
    title,
    meta,
    actions,
  }: {
    title: ReactNode
    meta?: ReactNode
    actions?: ReactNode
  }) =>
    createElement(
      "header",
      null,
      createElement("h1", null, title),
      meta ? createElement("div", { "data-testid": "page-header-meta" }, meta) : null,
      actions ? createElement("div", null, actions) : null,
    ),
  DataTable: <T,>({
    columns,
    rows,
    rowKey,
    searchable,
    searchPlaceholder,
    toolbar,
    emptyTitle,
    emptyText,
    onRowClick,
    "data-testid": testId = "data-table",
  }: {
    columns: Array<{ id: string; header: ReactNode; hideBelow?: string; cell: (r: T) => ReactNode }>
    rows: T[]
    rowKey: (r: T) => string
    searchable?: boolean
    searchPlaceholder?: string
    toolbar?: ReactNode
    emptyTitle?: string
    emptyText?: string
    onRowClick?: (r: T) => void
    "data-testid"?: string
  }) =>
    createElement(
      "div",
      { "data-testid": `${testId}-wrapper` },
      searchable || toolbar
        ? createElement(
            "div",
            { "data-testid": `${testId}-controls` },
            searchable
              ? createElement("input", {
                  type: "search",
                  placeholder: searchPlaceholder ?? "Filter rows...",
                  "aria-label": searchPlaceholder ?? "Filter rows...",
                })
              : null,
            toolbar ?? null,
          )
        : null,
      rows.length === 0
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
                columns.map((c) =>
                  createElement(
                    "th",
                    { key: c.id, "data-col-id": c.id, "data-hide-below": c.hideBelow },
                    c.header,
                  ),
                ),
              ),
            ),
            createElement(
              "tbody",
              null,
              rows.map((row) =>
                createElement(
                  "tr",
                  {
                    key: rowKey(row),
                    onClick: onRowClick ? () => onRowClick(row) : undefined,
                  },
                  columns.map((c) =>
                    createElement(
                      "td",
                      { key: c.id, "data-col-id": c.id, "data-hide-below": c.hideBelow },
                      c.cell(row),
                    ),
                  ),
                ),
              ),
            ),
          ),
    ),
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
        {
          type: "button",
          onClick: onClose,
          "aria-label": testSdkState.locale === "zh" ? "关闭" : "Close",
        },
        testSdkState.locale === "zh" ? "关闭" : "Close",
      ),
      children,
    )
  },
  Status: ({ value, label, tone }: { value: string; label?: string; tone?: string }) =>
    createElement("span", { "data-status": value, "data-tone": tone }, label ?? value),
  RelativeTime: ({ value }: { value: string | number | Date | null | undefined }) =>
    createElement("time", { dateTime: value ? String(value) : undefined }, value ? String(value) : "—"),
  StatGrid: ({ children, ...rest }: { children?: ReactNode; [k: string]: unknown }) =>
    createElement("div", rest, children),
  StatTile: ({
    label,
    value,
    detail,
    tone,
  }: {
    label: ReactNode
    value: ReactNode
    detail?: ReactNode
    tone?: string
  }) =>
    createElement(
      "div",
      { "data-testid": "stat-tile", "data-tone": tone ?? "default" },
      createElement("span", null, label),
      createElement("div", null, value),
      detail ? createElement("div", null, detail) : null,
    ),
  Sparkline: ({ label, values, min }: { label?: string; values: number[]; min?: number }) =>
    createElement("svg", {
      role: label ? "img" : undefined,
      "aria-label": label,
      "data-points": values.length,
      "data-min": min !== undefined ? String(min) : undefined,
    }),
  PluginLink: ({
    to,
    pluginId = "edge_health",
    children,
    ...rest
  }: {
    to: string
    pluginId?: string
    children?: ReactNode
    [k: string]: unknown
  }) => {
    const trimmed = to.replace(/^\/+|\/+$/g, "")
    const href = trimmed ? `/p/${pluginId}/${trimmed}` : `/p/${pluginId}`
    return createElement("a", { href, "data-plugin-id": pluginId, ...rest }, children)
  },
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
      { role: "dialog" },
      createElement("h2", null, request.title),
      createElement("p", null, request.description),
      createElement("span", null, request.targetValue),
      error ? createElement("p", { role: "alert" }, error) : null,
      createElement(
        "button",
        { type: "button", disabled: pending, onClick: onCancel },
        request.cancelButtonLabel ?? "Cancel",
      ),
      createElement(
        "button",
        { type: "button", disabled: pending, onClick: onConfirm },
        request.confirmButtonLabel ?? "Confirm",
      ),
    )
  },
  apiFetch: (path: string, options?: ApiFetchOptions) =>
    options !== undefined ? testSdkState.apiFetch(path, options) : testSdkState.apiFetch(path),
  useLocale: () => ({
    locale: testSdkState.locale,
    pathFor: (p: string) => p,
  }),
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
