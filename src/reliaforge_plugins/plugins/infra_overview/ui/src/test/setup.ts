import "@testing-library/jest-dom/vitest"
import { createElement, useEffect, useState, type ReactNode } from "react"
import { createPortal } from "react-dom"
import { HOST_MODULE_EXPORTS, SDK_VERSION, type ApiFetchOptions } from "@reliaforge/plugin-sdk"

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

function buildPathFor(path: string): string {
  return path.startsWith("/") ? path : `/${path}`
}

const STATUS_LABELS: Record<string, { en: string; zh: string }> = {
  healthy: { en: "Healthy", zh: "健康" },
  running: { en: "Running", zh: "运行中" },
  online: { en: "Online", zh: "在线" },
  synced: { en: "Synced", zh: "已同步" },
  normal: { en: "Normal", zh: "正常" },
  succeeded: { en: "Succeeded", zh: "成功" },
  ok: { en: "OK", zh: "正常" },
  degraded: { en: "Degraded", zh: "降级" },
  warning: { en: "Warning", zh: "警告" },
  stopped: { en: "Stopped", zh: "已停止" },
  offline: { en: "Offline", zh: "离线" },
  failed: { en: "Failed", zh: "失败" },
  blocked: { en: "Blocked", zh: "已拦截" },
  unknown: { en: "Unknown", zh: "未知" },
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
  DataTable: () => null,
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
    tone,
    ...rest
  }: {
    label: ReactNode
    value: ReactNode
    meta?: ReactNode
    detail?: ReactNode
    chart?: ReactNode
    tone?: string
    [k: string]: unknown
  }) =>
    createElement(
      "div",
      { "data-tile-tone": tone, ...rest },
      createElement("div", null, label, meta ?? null),
      createElement("div", null, value, chart ?? null),
      detail ? createElement("div", null, detail) : null,
    ),
  Sparkline: ({ label }: { label?: string }) => createElement("svg", { role: label ? "img" : undefined, "aria-label": label }),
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
    const raw = to.trim()
    const qIdx = raw.search(/[?#]/)
    const pathPart = qIdx === -1 ? raw : raw.slice(0, qIdx)
    const suffix = qIdx === -1 ? "" : raw.slice(qIdx)
    const trimmed = pathPart.replace(/^\/+|\/+$/g, "")
    const semantic = trimmed ? `/p/${pluginId}/${trimmed}` : `/p/${pluginId}`
    return createElement("a", { href: `${buildPathFor(semantic)}${suffix}`, ...rest }, children)
  },
  apiFetch: (path: string, options?: ApiFetchOptions) => testSdkState.apiFetch(path, options),
  createEventSource: () => ({ close: () => undefined }) as unknown as EventSource,
  createWebSocketUrl: (path: string) => `ws://127.0.0.1/api/v1${path}`,
  useLocale: () => ({
    locale: testSdkState.locale,
    pathFor: buildPathFor,
  }),
  usePluginPath: (pluginId = "infra_overview") => (sub = "") =>
    buildPathFor(`/p/${pluginId}${sub ? `/${sub}` : ""}`),
}

Object.defineProperty(globalThis, "__RELIAFORGE_HOST__", {
  value: { sdkVersion: SDK_VERSION, modules: { "@reliaforge/plugin-sdk": sdkModule } },
  configurable: true,
})
