import { fireEvent, render, screen, within } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import plugin from "./index"
import { resetTestSdk } from "./test/setup"

describe("observability plugin UI", () => {
  beforeEach(() => {
    resetTestSdk()
  })

  it("exports valid v1 plugin descriptor with meta", () => {
    expect(plugin.apiVersion).toBe("v1")
    expect(plugin.id).toBe("observability")
    expect(plugin.meta?.name).toBe("Observability")
    expect(plugin.meta?.nameZh).toBe("可观测性")
    expect(plugin.routes).toHaveLength(1)
  })

  it("renders inline header connectors, Loki logs, 4-col metrics without healthy pills, meta-alert toggle, and silence sheet", async () => {
    const apiFetch = vi.fn(async (path: string, options?: { method?: string }) => {
      if (path === "/plugins/observability/status") {
        return {
          prometheus: { configured: true, healthy: true },
          loki: { configured: true, healthy: true },
          alertmanager: { configured: true, healthy: true },
          links: [{ label: "Grafana", href: "https://grafana.example.com" }],
        }
      }
      if (path === "/plugins/observability/logs/labels") {
        return { labels: ["namespace", "app", "pod"] }
      }
      if (path.startsWith("/plugins/observability/logs/label/")) {
        return { label: "namespace", values: ["default", "monitoring"] }
      }
      if (path.startsWith("/plugins/observability/logs/query")) {
        return {
          query: '{namespace="default"} |= "timeout"',
          entries: [
            { timestamp: "2026-11-27T12:00:00Z", line: "upstream timeout", labels: { namespace: "default", pod: "web-1" } },
          ],
        }
      }
      if (path === "/plugins/observability/metrics/summary") {
        return {
          configured: true,
          cards: [
            {
              id: "node_cpu",
              label: "Node CPU",
              value: "6.2%",
              tone: "healthy",
              series: [
                { time: 1732700000, value: 5.1 },
                { time: 1732700060, value: 6.2 },
              ],
            },
            {
              id: "pod_restarts",
              label: "Pod Restarts (1h)",
              value: "3",
              tone: "warning",
              series: [{ time: 1732700000, value: 3 }],
            },
          ],
        }
      }
      if (path === "/plugins/observability/metrics/summary") {
        return {
          configured: true,
          cards: [
            {
              id: "node_cpu",
              label: "Node CPU",
              value: "6.2%",
              tone: "healthy",
              series: [{ time: 1732700000, value: 6.2 }],
            },
            {
              id: "node_memory",
              label: "Node Memory",
              value: "48.0%",
              tone: "healthy",
              series: [{ time: 1732700000, value: 48.0 }],
            },
          ],
        }
      }
      if (path === "/plugins/observability/alerts") {
        return {
          configured: true,
          read_only: false,
          firing_count: 1,
          silenced_count: 0,
          meta_count: 1,
          alerts: [
            {
              fingerprint: "fp-001",
              alertname: "KubePodCrashLooping",
              severity: "warning",
              namespace: "default",
              state: "active",
              summary: "Pod restarting",
              starts_at: "2026-11-27T11:00:00Z",
              labels: {},
              is_meta: false,
            },
            {
              fingerprint: "fp-meta",
              alertname: "Watchdog",
              severity: "none",
              namespace: "",
              state: "active",
              summary: "Deadmans switch",
              starts_at: "2026-11-27T11:00:00Z",
              labels: {},
              is_meta: true,
            },
          ],
          silences: [],
        }
      }
      if (path === "/plugins/observability/silences/preview" && options?.method === "POST") {
        return {
          token: "example-token-placeholder",
          action_id: "create_silence",
          target: "KubePodCrashLooping",
          risk: "reversible",
          summary: "Create 60m silence for KubePodCrashLooping",
          warnings: [],
          expires_at: "2026-11-27T12:10:00Z",
        }
      }
      if (path === "/plugins/observability/silences/execute" && options?.method === "POST") {
        return {
          audit_id: "aud-0003",
          action_id: "create_silence",
          target: "KubePodCrashLooping",
          status: "succeeded",
          message: "Silence created",
          details: {},
        }
      }
      throw new Error(`Unexpected path: ${path}`)
    })
    resetTestSdk({ apiFetch })

    const Page = plugin.routes![0].element
    render(<Page pluginId="observability" />)

    const connectors = await screen.findByTestId("observability-connectors")
    expect(connectors).toHaveTextContent("Prometheus")
    expect(connectors).toHaveTextContent("Loki")
    expect(connectors).toHaveTextContent("Alertmanager")
    expect(screen.queryByTestId("observability-backends")).toBeNull()

    expect(await screen.findByTestId("generated-logql")).toHaveTextContent('{namespace="default"} |= "timeout"')
    expect(screen.getByTestId("log-viewer")).toHaveTextContent("upstream timeout")

    fireEvent.click(screen.getByRole("tab", { name: "Metrics" }))
    const metricsGrid = await screen.findByTestId("metrics-cards-grid")
    expect(metricsGrid).toHaveTextContent("6.2%")
    expect(metricsGrid).not.toHaveTextContent("healthy")
    const tiles = screen.getAllByTestId("stat-tile")
    expect(tiles[0]).toHaveAttribute("data-tone", "default")
    expect(tiles[1]).toHaveAttribute("data-tone", "warning")

    fireEvent.click(screen.getByRole("tab", { name: "Alerts" }))
    const alertsTable = await screen.findByTestId("alerts-table")
    expect(alertsTable).toHaveTextContent("KubePodCrashLooping")
    expect(alertsTable).not.toHaveTextContent("Watchdog")

    fireEvent.click(screen.getByRole("button", { name: "Show system alerts (1)" }))
    expect(screen.getByTestId("alerts-table")).toHaveTextContent("Watchdog")

    expect(screen.queryByTestId("create-silence-sheet")).toBeNull()
    const silenceButtons = screen.getAllByRole("button", { name: "Silence" })
    fireEvent.click(silenceButtons[0])

    const sheet = await screen.findByTestId("create-silence-sheet")
    expect(sheet).toHaveAttribute("role", "dialog")

    fireEvent.click(screen.getByText("Add matcher"))
    fireEvent.change(screen.getByLabelText("Label 3"), { target: { value: "severity" } })
    fireEvent.click(screen.getByText("Preview Silence"))
    expect(await screen.findByRole("alert")).toHaveTextContent("Every matcher row")

    fireEvent.change(screen.getByLabelText("Value 3"), { target: { value: "warning" } })
    fireEvent.click(screen.getByText("Preview Silence"))
    const confirmDialog = await screen.findByTestId("confirm-action-dialog")
    expect(confirmDialog).toHaveTextContent("Create 60m silence for KubePodCrashLooping")

    const beforeRefreshCalls = apiFetch.mock.calls.filter(([p]) => String(p) === "/plugins/observability/alerts").length
    fireEvent.click(within(confirmDialog).getByRole("button", { name: "Cancel" }))
    fireEvent.click(within(sheet).getByRole("button", { name: "Close" }))
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }))
    await screen.findByTestId("alerts-table")
    const afterRefreshCalls = apiFetch.mock.calls.filter(([p]) => String(p) === "/plugins/observability/alerts").length
    expect(afterRefreshCalls - beforeRefreshCalls).toBe(1)
  })

  it("executes silence creation and expiry in Chinese locale and renders unconfigured states", async () => {
    const apiFetch = vi.fn(async (path: string, options?: { method?: string }) => {
      if (path === "/plugins/observability/status") {
        return {
          prometheus: { configured: true, healthy: true },
          loki: { configured: false, healthy: false },
          alertmanager: { configured: true, healthy: true },
          links: [],
        }
      }
      if (path === "/plugins/observability/metrics/summary") {
        return {
          configured: true,
          cards: [
            {
              id: "node_cpu",
              label: "Node CPU",
              value: "6.2%",
              tone: "healthy",
              series: [{ time: 1732700000, value: 6.2 }],
            },
            {
              id: "node_memory",
              label: "Node Memory",
              value: "48.0%",
              tone: "healthy",
              series: [{ time: 1732700000, value: 48.0 }],
            },
          ],
        }
      }
      if (path === "/plugins/observability/alerts") {
        return {
          configured: true,
          read_only: false,
          firing_count: 0,
          silenced_count: 1,
          meta_count: 0,
          alerts: [],
          silences: [
            {
              id: "sil-1",
              created_by: "sajo",
              comment: "维护",
              starts_at: "2026-11-27T10:00:00Z",
              ends_at: "2026-11-27T12:00:00Z",
              state: "active",
              matchers: [{ name: "alertname", value: "HighMem", is_regex: false }],
            },
          ],
        }
      }
      if (path === "/plugins/observability/silences/preview" && options?.method === "POST") {
        return {
          token: "example-token-placeholder",
          action_id: "create_silence",
          target: "alertname=HighMem",
          risk: "reversible",
          summary: "创建静默规则",
          warnings: [],
          expires_at: "2026-11-27T12:10:00Z",
        }
      }
      if (path === "/plugins/observability/silences/execute" && options?.method === "POST") {
        return {
          audit_id: "aud-0100",
          action_id: "create_silence",
          target: "alertname=HighMem",
          status: "succeeded",
          message: "静默已创建",
          details: {},
        }
      }
      if (path === "/plugins/observability/silences/sil-1/expire/preview" && options?.method === "POST") {
        return {
          token: "example-token-placeholder",
          action_id: "expire_silence",
          target: "sil-1",
          risk: "reversible",
          summary: "结束静默 sil-1",
          warnings: [],
          expires_at: "2026-11-27T12:10:00Z",
        }
      }
      if (path === "/plugins/observability/silences/sil-1/expire/execute" && options?.method === "POST") {
        return {
          audit_id: "aud-0101",
          action_id: "expire_silence",
          target: "sil-1",
          status: "succeeded",
          message: "静默已结束",
          details: {},
        }
      }
      throw new Error(`Unexpected path: ${path}`)
    })
    resetTestSdk({ locale: "zh", apiFetch })

    const Page = plugin.routes![0].element
    render(<Page pluginId="observability" />)

    expect(await screen.findByTestId("empty-state")).toHaveTextContent("Loki 未配置")

    fireEvent.click(screen.getByRole("tab", { name: "指标" }))
    const metricsGrid = await screen.findByTestId("metrics-cards-grid")
    expect(metricsGrid).toHaveTextContent("节点 CPU")
    expect(metricsGrid).toHaveTextContent("节点内存")

    fireEvent.click(screen.getByRole("tab", { name: "告警" }))
    expect(await screen.findByTestId("silences-table")).toHaveTextContent("alertname=HighMem")

    fireEvent.click(screen.getByRole("button", { name: "新建静默" }))
    const sheet = await screen.findByTestId("create-silence-sheet")
    fireEvent.change(within(sheet).getByLabelText("匹配值 1"), { target: { value: "HighMem" } })
    fireEvent.click(within(sheet).getByText("预览并创建静默"))
    const dialog = await screen.findByTestId("confirm-action-dialog")
    fireEvent.click(within(dialog).getByRole("button", { name: "确认执行" }))
    expect(await screen.findByText(/aud-0100/)).toBeInTheDocument()
    expect(screen.queryByTestId("create-silence-sheet")).toBeNull()

    fireEvent.click(screen.getByRole("button", { name: "结束" }))
    const expireDialog = await screen.findByTestId("confirm-action-dialog")
    expect(expireDialog).toHaveTextContent("结束静默 sil-1")
    fireEvent.click(within(expireDialog).getByRole("button", { name: "确认执行" }))
    expect(await screen.findByText(/aud-0101/)).toBeInTheDocument()
  })
})
