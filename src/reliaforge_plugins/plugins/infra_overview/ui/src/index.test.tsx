import { fireEvent, render, screen } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import plugin from "./index"
import { resetTestSdk } from "./test/setup"

const mockSnapshot = {
  generated_at: "2026-11-27T12:00:00Z",
  providers: [
    { id: "proxmox", status: "healthy", summary: "1 node, 2 guests" },
    { id: "kubernetes", status: "degraded", summary: "1/1 ready, 1 warning" },
    { id: "observability", status: "unavailable", summary: "not configured" },
  ],
  topology: [
    {
      host: "pve-01",
      status: "online",
      cpu_ratio: 0.12,
      mem_ratio: 0.5,
      guests: [{ vmid: 102, kind: "qemu", name: "cluster-01", status: "running", k8s_node: "node-01" }],
    },
  ],
  kubernetes: { nodes_ready: 1, nodes_total: 1, pods_running: 40, pods_total: 42, warning_events: 1 },
  alerts: null,
  argocd: { total: 10, synced: 10, healthy: 10 },
  recent_audit: [
    {
      id: "aud-0001",
      occurred_at: "2026-11-27T11:55:00Z",
      actor: "operator",
      plugin_id: "kubernetes",
      action_id: "rollout_restart",
      target: "deployment/default/web",
      status: "succeeded",
    },
  ],
  catalog: [
    {
      id: "app-1",
      name: "Finance",
      category: "Apps",
      status: "healthy",
      summary: "1/1 Ready",
      workload_ref: "Deployment/finance/api",
      links: [{ label: "Open", href: "https://app.example.com" }],
    },
    {
      id: "app-2",
      name: "Grafana",
      category: "Observability",
      status: "healthy",
      summary: "Dashboards",
      workload_ref: "Deployment/monitoring/grafana",
      links: [],
    },
  ],
  platform_links: [{ label: "Grafana", href: "https://grafana.example.com" }],
}

describe("infra_overview plugin UI", () => {
  beforeEach(() => {
    resetTestSdk()
  })

  it("exports both root route and overviewWidgets", () => {
    expect(plugin.apiVersion).toBe("v1")
    expect(plugin.id).toBe("infra_overview")
    expect(plugin.routes).toHaveLength(1)
    expect(plugin.routes?.[0].path).toBe("")
    expect(plugin.overviewWidgets).toHaveLength(1)
    expect(plugin.overviewWidgets?.[0].id).toBe("infra-health")
  })

  it("renders full page topology, partial degradation, catalog filtering, and localized PluginLinks", async () => {
    resetTestSdk({
      locale: "zh",
      apiFetch: vi.fn(async () => mockSnapshot),
    })

    const Page = plugin.routes![0].element
    render(<Page pluginId="infra_overview" />)

    expect(await screen.findByTestId("infra-providers")).toHaveTextContent("proxmox")
    expect(screen.getByTestId("infra-topology")).toHaveTextContent("cluster-01")
    expect(screen.getByTestId("infra-summary-tiles")).toHaveTextContent("不可用")
    expect(screen.getByTestId("infra-catalog")).toHaveTextContent("Finance")

    const obsProviderLabel = screen.getByText("observability")
    expect(obsProviderLabel.closest("a")).toBeNull()

    const k8sLink = screen.getByText(/K8s 节点: node-01/).closest("a")
    expect(k8sLink).toHaveAttribute("href", "/zh/p/kubernetes")

    fireEvent.click(screen.getByRole("button", { name: "Apps" }))
    expect(screen.getByTestId("infra-catalog")).toHaveTextContent("Finance")
    expect(screen.getByTestId("infra-catalog")).not.toHaveTextContent("Grafana")
  })

  it("renders compact overviewWidget with localized workspace link", async () => {
    resetTestSdk({
      locale: "zh",
      apiFetch: vi.fn(async () => mockSnapshot),
    })

    const Widget = plugin.overviewWidgets![0].component
    render(<Widget pluginId="infra_overview" />)

    const widget = await screen.findByTestId("infra-health-widget")
    expect(widget).toHaveTextContent("1 node, 2 guests")
    const link = screen.getByText("打开基础设施全景").closest("a")
    expect(link).toHaveAttribute("href", "/zh/p/infra_overview")
  })
})
