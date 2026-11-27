import "@testing-library/jest-dom/vitest"
import { createElement, type ReactNode } from "react"
import { HOST_MODULE_EXPORTS, SDK_VERSION, THEME_TOKEN_KEYS, type ApiFetchOptions } from "@reliaforge/plugin-sdk"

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

function buildPathFor(locale: "en" | "zh", path: string): string {
  const normalized = path.startsWith("/") ? path : `/${path}`
  if (locale === "zh") return normalized === "/" ? "/zh" : `/zh${normalized}`
  return normalized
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
  DataTable: () => null,
  ConfirmActionDialog: () => null,
  LogViewer: () => null,
  TerminalPane: () => null,
  PluginLink: ({
    to,
    pluginId = "infra_overview",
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
  createEventSource: () => ({ close: () => undefined }) as unknown as EventSource,
  createWebSocketUrl: (path: string) => `ws://127.0.0.1/api/v1${path}`,
  useLocale: () => ({
    locale: testSdkState.locale,
    pathFor: (p: string) => buildPathFor(testSdkState.locale, p),
    switchLocale: () => undefined,
  }),
  usePluginPath: (pluginId = "infra_overview") => (sub = "") =>
    buildPathFor(testSdkState.locale, `/p/${pluginId}${sub ? `/${sub}` : ""}`),
}

Object.defineProperty(globalThis, "__RELIAFORGE_HOST__", {
  value: { sdkVersion: SDK_VERSION, modules: { "@reliaforge/plugin-sdk": sdkModule } },
  configurable: true,
})
