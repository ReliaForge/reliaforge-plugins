import "@testing-library/jest-dom/vitest"
import { createElement, type ReactNode } from "react"
import { HOST_MODULE_EXPORTS, SDK_VERSION, THEME_TOKEN_KEYS, type ApiFetchOptions } from "@reliaforge/plugin-sdk"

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

const sdkModule = {
  SDK_VERSION,
  HOST_MODULE_EXPORTS,
  THEME_TOKEN_KEYS,
  Card: ({ children, ...rest }: { children?: ReactNode; [k: string]: unknown }) => createElement("div", rest, children),
  CardHeader: ({ children, ...rest }: { children?: ReactNode; [k: string]: unknown }) => createElement("div", rest, children),
  CardContent: ({ children, ...rest }: { children?: ReactNode; [k: string]: unknown }) => createElement("div", rest, children),
  Button: ({ children, ...rest }: { children?: ReactNode; [k: string]: unknown }) => createElement("button", rest, children),
  Badge: ({ children, tone, ...rest }: { children?: ReactNode; tone?: string; [k: string]: unknown }) =>
    createElement("span", { "data-tone": tone, ...rest }, children),
  StatePanel: ({ kind, title, description }: { kind: string; title: string; description: string }) =>
    createElement("div", { "data-testid": `${kind}-state` }, createElement("h2", null, title), createElement("p", null, description)),
  PageHeader: ({ title, description, actions }: { title: string; description: string; actions?: ReactNode }) =>
    createElement("header", null, createElement("h1", null, title), createElement("p", null, description), actions ?? null),
  DataTable: <T,>({
    columns,
    rows,
    rowKey,
    emptyTitle,
    "data-testid": testId = "data-table",
  }: {
    columns: Array<{ id: string; header: ReactNode; cell: (r: T) => ReactNode }>
    rows: T[]
    rowKey: (r: T) => string
    emptyTitle?: string
    "data-testid"?: string
  }) => {
    if (rows.length === 0) return createElement("div", { "data-testid": `${testId}-empty` }, emptyTitle ?? "Empty")
    return createElement(
      "table",
      { "data-testid": testId },
      createElement("tbody", null, rows.map((row) => createElement("tr", { key: rowKey(row) }, columns.map((c) => createElement("td", { key: c.id }, c.cell(row)))))),
    )
  },
  ConfirmActionDialog: ({
    open,
    request,
    onConfirm,
    onCancel,
  }: {
    open: boolean
    request: { title: string; description: string; argocdManagedWarning?: string; confirmButtonLabel?: string; cancelButtonLabel?: string } | null
    onConfirm: () => void
    onCancel: () => void
  }) => {
    if (!open || !request) return null
    return createElement(
      "div",
      { role: "dialog" },
      createElement("h2", null, request.title),
      createElement("p", null, request.description),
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
    lines?: Array<{ id?: string; message: string }>
    streamUrl?: string
    parseLine?: (ev: MessageEvent<string>) => { message: string } | null
    title?: string
  }) => {
    const sample = parseLine
      ? parseLine({ data: JSON.stringify({ line: "parsed-sse-line" }) } as MessageEvent<string>)
      : null
    return createElement(
      "section",
      { "data-testid": "log-viewer", "data-stream-url": streamUrl ?? "" },
      title ? createElement("h3", null, title) : null,
      sample ? createElement("span", { "data-testid": "parsed-sse-sample" }, sample.message) : null,
      lines.map((l, i) => createElement("div", { key: l.id ?? i }, l.message)),
    )
  },
  TerminalPane: ({ connection, title }: { connection: { wsUrl: string } | null; title?: string }) =>
    createElement("section", { "data-testid": "terminal-pane", "data-ws-url": connection?.wsUrl ?? "" }, title ?? "Terminal"),
  PluginLink: ({ children }: { children?: ReactNode }) => createElement("a", null, children),
  apiFetch: (path: string, options?: ApiFetchOptions) => testSdkState.apiFetch(path, options),
  createEventSource: () => ({ close: () => undefined }) as unknown as EventSource,
  createWebSocketUrl: (path: string) => testSdkState.createWebSocketUrl(path),
  useLocale: () => ({
    locale: testSdkState.locale,
    pathFor: (p: string) => p,
    switchLocale: () => undefined,
  }),
  usePluginPath: () => (sub = "") => `/p/kubernetes/${sub}`,
}

Object.defineProperty(globalThis, "__RELIAFORGE_HOST__", {
  value: { sdkVersion: SDK_VERSION, modules: { "@reliaforge/plugin-sdk": sdkModule } },
  configurable: true,
})
