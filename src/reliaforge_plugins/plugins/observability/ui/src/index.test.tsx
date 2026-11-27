import { fireEvent, render, screen } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import plugin from "./index"
import { resetTestSdk } from "./test/setup"

describe("observability plugin UI", () => {
  beforeEach(() => {
    resetTestSdk()
  })

  it("exports valid v1 plugin descriptor", () => {
    expect(plugin.apiVersion).toBe("v1")
    expect(plugin.id).toBe("observability")
    expect(plugin.routes).toHaveLength(1)
  })

  it("renders status pills, Loki log query, metrics sparklines, and silence preview", async () => {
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
          ],
        }
      }
      if (path === "/plugins/observability/alerts") {
        return {
          configured: true,
          read_only: false,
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

    expect(await screen.findByTestId("observability-backends")).toHaveTextContent("Prometheus")
    expect(await screen.findByTestId("generated-logql")).toHaveTextContent('{namespace="default"} |= "timeout"')
    expect(screen.getByTestId("log-viewer")).toHaveTextContent("upstream timeout")

    fireEvent.click(screen.getByRole("tab", { name: "Metrics" }))
    expect(await screen.findByTestId("metrics-cards-grid")).toHaveTextContent("6.2%")

    fireEvent.click(screen.getByRole("tab", { name: "Alerts & Silences" }))
    expect(await screen.findByTestId("alerts-table")).toHaveTextContent("KubePodCrashLooping")

    fireEvent.click(screen.getByText("Silence"))
    fireEvent.click(screen.getByText("Add matcher"))
    fireEvent.change(screen.getByLabelText("Label 3"), { target: { value: "severity" } })
    fireEvent.click(screen.getByText("Preview Silence"))
    expect(await screen.findByRole("alert")).toHaveTextContent("Every non-empty matcher row")

    fireEvent.change(screen.getByLabelText("Value 3"), { target: { value: "warning" } })
    fireEvent.click(screen.getByText("Preview Silence"))
    expect(await screen.findByRole("dialog")).toHaveTextContent("Create 60m silence")

    const beforeRefreshCalls = apiFetch.mock.calls.filter(([p]) => String(p) === "/plugins/observability/alerts").length
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }))
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }))
    await screen.findByTestId("alerts-table")
    const afterRefreshCalls = apiFetch.mock.calls.filter(([p]) => String(p) === "/plugins/observability/alerts").length
    expect(afterRefreshCalls - beforeRefreshCalls).toBe(1)
  })
})
