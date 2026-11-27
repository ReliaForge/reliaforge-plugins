import { fireEvent, render, screen, within } from "@testing-library/react"
import { MemoryRouter, useLocation } from "react-router-dom"
import { beforeEach, describe, expect, it, vi } from "vitest"
import plugin from "./index"
import { resetTestSdk } from "./test/setup"

function LocationProbe() {
  const location = useLocation()
  return <div data-testid="current-route">{location.pathname}</div>
}

const mockSnapshot = {
  generated_at: "2026-11-27T12:00:00Z",
  providers: [
    {
      id: "proxmox",
      status: "healthy",
      summary: "1 node, 2 guests",
      metrics: { nodes: 1, guests: 2, vms_running: 1, vms_total: 1, lxcs_running: 1, lxcs_total: 1 },
    },
    {
      id: "kubernetes",
      status: "degraded",
      summary: "1/1 ready, 1 warning",
      metrics: { nodes_ready: 1, nodes_total: 1, pods_running: 40, pods_total: 72, warning_events: 1, restarting_pods: 0 },
    },
    {
      id: "observability",
      status: "unavailable",
      summary: "not configured",
    },
    {
      id: "gitops_argocd",
      status: "healthy",
      summary: "10/10 synced, 10/10 healthy",
      metrics: { synced: 10, healthy: 10, total: 10, out_of_sync: 0, degraded: 0 },
    },
  ],
  attention_items: [
    {
      id: "k8s-pod:default/api-0",
      source: "kubernetes",
      severity: "warning" as const,
      kind: "pod_restarts",
      target: "default/api-0",
      count: 3,
      detail: "3 restarts",
      route: "/p/kubernetes",
    },
  ],
  topology: [
    {
      host: "pve-01",
      status: "online",
      cpu_ratio: 0.12,
      mem_ratio: 0.5,
      guests: [
        {
          vmid: 102,
          kind: "qemu",
          name: "cluster-01",
          status: "running",
          cpu_ratio: 0.2,
          mem_ratio: 0.55,
          k8s_node: "node-01",
          k8s_node_detail: {
            name: "node-01",
            ready: true,
            pods_running: 40,
            pods_total: 72,
            cpu_ratio: 0.25,
            mem_ratio: 0.6,
          },
        },
        {
          vmid: 101,
          kind: "qemu",
          name: "fnos-nas",
          status: "running",
          cpu_ratio: 0.05,
          mem_ratio: 0.3,
          k8s_node: null,
          k8s_node_detail: null,
        },
      ],
    },
  ],
  kubernetes: {
    nodes_ready: 1,
    nodes_total: 1,
    pods_running: 40,
    pods_total: 72,
    pods_succeeded: 32,
    pods_unhealthy: 0,
    warning_events: 1,
    restarting_pods: 0,
  },
  alerts: null,
  argocd: { total: 10, synced: 10, healthy: 10, out_of_sync: 0, degraded: 0 },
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
      proxmox_vmid: null,
      links: [{ label: "Open", href: "https://app.example.com" }],
    },
    {
      id: "fnos-nas",
      name: "FNOS NAS",
      category: "Storage",
      status: "healthy",
      summary: "QEMU 101 · running",
      workload_ref: null,
      proxmox_vmid: 101,
      links: [],
    },
  ],
  platform_links: [{ label: "Grafana", href: "https://grafana.example.com" }],
}

describe("infra_overview plugin UI", () => {
  beforeEach(() => {
    resetTestSdk()
  })

  it("exports plugin meta, root route, and overviewWidgets", () => {
    expect(plugin.apiVersion).toBe("v1")
    expect(plugin.id).toBe("infra_overview")
    expect(plugin.meta?.name).toBe("Overview")
    expect(plugin.meta?.nameZh).toBe("总览")
    expect(plugin.routes).toHaveLength(1)
    expect(plugin.routes?.[0].path).toBe("")
    expect(plugin.overviewWidgets).toHaveLength(1)
    expect(plugin.overviewWidgets?.[0].id).toBe("infra-health")
  })

  it("renders quick links menu, warning-toned attention strip, 5 KPI tiles, localized catalog, and navigates on click", async () => {
    resetTestSdk({
      locale: "zh",
      apiFetch: vi.fn(async () => mockSnapshot),
    })

    const Page = plugin.routes![0].element
    render(
      <MemoryRouter initialEntries={["/"]}>
        <Page pluginId="infra_overview" />
        <LocationProbe />
      </MemoryRouter>,
    )

    const attnStrip = await screen.findByTestId("infra-attention-strip")
    expect(attnStrip).toHaveTextContent("3 次重启")
    expect(attnStrip).toHaveClass("border-warning/35")
    expect(screen.getByTestId("page-header-meta")).toHaveTextContent("1 项需关注")
    expect(screen.queryByTestId("infra-providers")).toBeNull()

    const quickLinks = screen.getByTestId("infra-quick-links")
    fireEvent.click(within(quickLinks).getByRole("button", { name: "快捷入口" }))
    expect(within(quickLinks).getByRole("menuitem", { name: "Grafana" })).toHaveAttribute(
      "href",
      "https://grafana.example.com",
    )

    const kpis = screen.getByTestId("infra-summary-tiles")
    expect(kpis).toHaveTextContent("12%")
    expect(kpis).toHaveTextContent("40 运行中")
    expect(kpis).toHaveTextContent("32 已完成")
    expect(kpis).toHaveTextContent("不可用")

    const topology = screen.getByTestId("infra-topology")
    expect(topology).toHaveTextContent("cluster-01")
    expect(topology).toHaveTextContent("node-01")
    expect(topology).toHaveTextContent("40/72 Pods")
    expect(screen.getByTestId("infra-recent-audit")).toHaveTextContent("rollout_restart")

    const catalog = screen.getByTestId("infra-catalog")
    expect(catalog).toHaveTextContent("1/1 就绪")
    expect(catalog).toHaveTextContent("打开")
    expect(catalog).toHaveTextContent("FNOS NAS")
    expect(catalog).toHaveTextContent("QEMU 101 · 运行中")

    fireEvent.click(screen.getByText("default/api-0"))
    expect(screen.getByTestId("current-route")).toHaveTextContent("/p/kubernetes")

    fireEvent.click(within(topology).getByText("pve-01"))
    expect(screen.getByTestId("current-route")).toHaveTextContent("/p/proxmox")

    fireEvent.click(screen.getByRole("button", { name: "Apps" }))
    expect(catalog).toHaveTextContent("Finance")
    expect(catalog).not.toHaveTextContent("FNOS NAS")
  })

  it("hides attention strip and recent audit when empty, showing all-healthy status", async () => {
    resetTestSdk({
      locale: "zh",
      apiFetch: vi.fn(async () => ({
        ...mockSnapshot,
        attention_items: [],
        recent_audit: [],
      })),
    })

    const Page = plugin.routes![0].element
    render(
      <MemoryRouter initialEntries={["/"]}>
        <Page pluginId="infra_overview" />
      </MemoryRouter>,
    )

    expect(await screen.findByTestId("page-header-meta")).toHaveTextContent("全部正常")
    expect(screen.queryByTestId("infra-attention-strip")).toBeNull()
    expect(screen.queryByTestId("infra-recent-audit")).toBeNull()
  })

  it("renders compact overviewWidget with localized metrics and single-prefix link", async () => {
    resetTestSdk({
      locale: "zh",
      apiFetch: vi.fn(async () => mockSnapshot),
    })

    const Widget = plugin.overviewWidgets![0].component
    render(
      <MemoryRouter>
        <Widget pluginId="infra_overview" />
      </MemoryRouter>,
    )

    const widget = await screen.findByTestId("infra-health-widget")
    expect(widget).toHaveTextContent("1 节点 · 2 实例")
    expect(widget).not.toHaveTextContent("1 node, 2 guests")
    const link = screen.getByText("打开总览").closest("a")
    expect(link).toHaveAttribute("href", "/p/infra_overview")
  })
})
