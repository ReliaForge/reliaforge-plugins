import "@testing-library/jest-dom/vitest"
import { createElement, type ReactNode } from "react"
import { HOST_MODULE_EXPORTS, SDK_VERSION, THEME_TOKEN_KEYS, type ApiFetchOptions } from "@reliaforge/plugin-sdk"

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

function buildPathFor(locale: "en" | "zh", path: string): string {
  const normalized = path.startsWith("/") ? path : `/${path}`
  if (locale === "zh") return normalized === "/" ? "/zh" : `/zh${normalized}`
  return normalized
}

const sdkModule = {
  SDK_VERSION,
  HOST_MODULE_EXPORTS,
  THEME_TOKEN_KEYS,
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
    description: string
    onRetry?: () => void
    action?: ReactNode
  }) =>
    createElement(
      "div",
      { "data-testid": `${kind}-state` },
      createElement("h2", null, title),
      createElement("p", null, description),
      onRetry ? createElement("button", { type: "button", onClick: onRetry }, "Retry") : null,
      action ?? null,
    ),
  PageHeader: ({
    eyebrow,
    title,
    description,
    actions,
  }: {
    eyebrow?: string
    title: string
    description: string
    actions?: ReactNode
  }) =>
    createElement(
      "header",
      null,
      eyebrow ? createElement("p", null, eyebrow) : null,
      createElement("h1", null, title),
      createElement("p", null, description),
      actions ? createElement("div", null, actions) : null,
    ),
  DataTable: <T,>({
    columns,
    rows,
    rowKey,
    emptyTitle,
    onRowClick,
    "data-testid": testId = "data-table",
  }: {
    columns: Array<{ id: string; header: ReactNode; cell: (r: T) => ReactNode }>
    rows: T[]
    rowKey: (r: T) => string
    emptyTitle?: string
    onRowClick?: (r: T) => void
    "data-testid"?: string
  }) => {
    if (rows.length === 0) {
      return createElement("div", { "data-testid": `${testId}-empty` }, emptyTitle ?? "Empty")
    }
    return createElement(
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
        rows.map((row) =>
          createElement(
            "tr",
            { key: rowKey(row), onClick: onRowClick ? () => onRowClick(row) : undefined },
            columns.map((c) => createElement("td", { key: c.id }, c.cell(row))),
          ),
        ),
      ),
    )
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
      warningBanner?: string
      argocdManagedWarning?: string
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
      request.warningBanner ? createElement("p", null, request.warningBanner) : null,
      request.argocdManagedWarning ? createElement("p", null, request.argocdManagedWarning) : null,
      error ? createElement("p", { role: "alert" }, error) : null,
      createElement("button", { type: "button", disabled: pending, onClick: onCancel }, request.cancelButtonLabel ?? "Cancel"),
      createElement("button", { type: "button", disabled: pending, onClick: onConfirm }, request.confirmButtonLabel ?? "Confirm"),
    )
  },
  LogViewer: ({
    lines = [],
    streamUrl,
    title,
    emptyMessage,
    error,
  }: {
    lines?: Array<{ id?: string; message: string }>
    streamUrl?: string
    title?: string
    emptyMessage?: string
    error?: string | null
  }) =>
    createElement(
      "section",
      { "data-testid": "log-viewer", "data-stream-url": streamUrl ?? "" },
      title ? createElement("h3", null, title) : null,
      error ? createElement("p", { role: "alert" }, error) : null,
      lines.length === 0
        ? createElement("p", null, emptyMessage ?? "No logs")
        : lines.map((l, i) => createElement("div", { key: l.id ?? i }, l.message)),
    ),
  TerminalPane: ({
    connection,
    title,
  }: {
    connection: { wsUrl: string } | null
    title?: string
  }) =>
    createElement("section", {
      "data-testid": "terminal-pane",
      "data-ws-url": connection?.wsUrl ?? "",
    }, title ?? "Terminal"),
  PluginLink: ({
    to,
    pluginId = "ops_audit",
    children,
    ...rest
  }: {
    to: string
    pluginId?: string
    children?: ReactNode
    [k: string]: unknown
  }) => {
    const trimmed = to.replace(/^\/+|\/+$/g, "")
    const semantic = trimmed ? `/p/${pluginId}/${trimmed}` : `/p/${pluginId}`
    return createElement("a", { href: buildPathFor(testSdkState.locale, semantic), ...rest }, children)
  },
  apiFetch: (path: string, options?: ApiFetchOptions) => testSdkState.apiFetch(path, options),
  createEventSource: (path: string, init?: EventSourceInit) => testSdkState.createEventSource(path, init),
  createWebSocketUrl: (path: string) => testSdkState.createWebSocketUrl(path),
  useLocale: () => ({
    locale: testSdkState.locale,
    pathFor: (p: string) => buildPathFor(testSdkState.locale, p),
    switchLocale: (next: "en" | "zh") => {
      testSdkState.locale = next
    },
  }),
  usePluginPath: (pluginId = "ops_audit") => (sub = "") => {
    const trimmed = sub.replace(/^\/+|\/+$/g, "")
    const semantic = trimmed ? `/p/${pluginId}/${trimmed}` : `/p/${pluginId}`
    return buildPathFor(testSdkState.locale, semantic)
  },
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
