import { fireEvent, render, screen, within } from "@testing-library/react"
import { MemoryRouter, useLocation } from "react-router-dom"
import { beforeEach, describe, expect, it, vi } from "vitest"
import plugin from "./index"
import { resetTestSdk } from "./test/setup"

function LocationProbe() {
  const location = useLocation()
  return <div data-testid="current-route">{location.pathname}{location.search}</div>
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
      risk: "reversible",
      status: "succeeded",
      summary: "Restarted deployment",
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

    const recentAudit = screen.getByTestId("infra-recent-audit")
    expect(recentAudit).toHaveTextContent("rollout_restart")
    expect(recentAudit).toHaveTextContent("Restarted deployment")
    expect(recentAudit).toHaveTextContent("可逆")

    const catalog = screen.getByTestId("infra-catalog")
    expect(catalog).toHaveTextContent("1/1 就绪")
    expect(catalog).toHaveTextContent("打开")
    expect(catalog).toHaveTextContent("应用")
    expect(catalog).toHaveTextContent("存储")
    expect(catalog).toHaveTextContent("FNOS NAS")
    expect(catalog).toHaveTextContent("QEMU 101 · 运行中")

    fireEvent.click(screen.getByText("default/api-0"))
    expect(screen.getByTestId("current-route")).toHaveTextContent("/p/kubernetes")

    fireEvent.click(within(topology).getByText("pve-01"))
    expect(screen.getByTestId("current-route")).toHaveTextContent("/p/proxmox")

    fireEvent.click(within(recentAudit).getByText("rollout_restart"))
    expect(screen.getByTestId("current-route")).toHaveTextContent("/p/ops_audit")

    const externalLink = within(catalog).getByRole("link", { name: "打开" })
    const preventNav = (event: Event) => event.preventDefault()
    document.addEventListener("click", preventNav, true)
    fireEvent.click(externalLink)
    document.removeEventListener("click", preventNav, true)
    expect(screen.getByTestId("current-route")).toHaveTextContent("/p/ops_audit")

    fireEvent.click(within(catalog).getByText("Finance"))
    expect(screen.getByTestId("current-route")).toHaveTextContent("/p/kubernetes?ns=finance&q=api")

    fireEvent.click(within(catalog).getByText("FNOS NAS"))
    expect(screen.getByTestId("current-route")).toHaveTextContent("/p/proxmox?vmid=101")

    fireEvent.click(screen.getByRole("button", { name: "应用" }))
    expect(catalog).toHaveTextContent("Finance")
    expect(catalog).not.toHaveTextContent("FNOS NAS")
  })

  it("hides attention strip and renders compact empty hint for recent audit when empty", async () => {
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
    const recentAudit = screen.getByTestId("infra-recent-audit")
    expect(recentAudit).toHaveTextContent("暂无最近操作记录")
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

  it("renders docker, edge_health, and storage_backup cards, triage links, and widget anomalies in EN and ZH", async () => {
    const extendedSnapshot = {
      ...mockSnapshot,
      providers: [
        ...mockSnapshot.providers,
        {
          id: "docker_compose",
          status: "degraded",
          summary: "1/2 stacks, 4/5 running",
          metrics: {
            stacks_total: 2,
            stacks_healthy: 1,
            containers_total: 5,
            containers_running: 4,
            containers_unhealthy: 1,
            containers_exited: 0,
          },
        },
        {
          id: "edge_health",
          status: "degraded",
          summary: "3/4 targets, 2 certs, 2 dns",
          metrics: {
            targets_total: 4,
            targets_healthy: 3,
            targets_degraded: 1,
            targets_down: 0,
            certs_total: 2,
            certs_expiring_soon: 1,
            certs_expired: 0,
            dns_total: 2,
            dns_failing: 1,
            min_cert_days_remaining: 11,
          },
        },
        {
          id: "storage_backup",
          status: "degraded",
          summary: "1/2 mounts, 1/1 pools, 2/3 fresh",
          metrics: {
            mounts_total: 2,
            mounts_healthy: 1,
            mounts_unhealthy: 1,
            pools_total: 1,
            pools_degraded: 0,
            backups_total: 3,
            backups_fresh: 2,
            backups_stale: 1,
            backups_failed: 0,
          },
        },
      ],
      docker: {
        configured: true,
        read_only: true,
        stacks_total: 2,
        stacks_healthy: 1,
        containers_total: 5,
        containers_running: 4,
        containers_unhealthy: 1,
        containers_exited: 0,
      },
      edge_health: {
        configured: true,
        targets_total: 4,
        targets_healthy: 3,
        targets_degraded: 1,
        targets_down: 0,
        certs_total: 2,
        certs_expiring_soon: 1,
        certs_expired: 0,
        dns_total: 2,
        dns_failing: 1,
        min_cert_days_remaining: 11,
      },
      storage_backup: {
        configured: true,
        mounts_total: 2,
        mounts_healthy: 1,
        mounts_unhealthy: 1,
        pools_total: 1,
        pools_degraded: 0,
        backups_total: 3,
        backups_fresh: 2,
        backups_stale: 1,
        backups_failed: 0,
      },
      attention_items: [
        {
          id: "docker:c1",
          source: "docker_compose",
          severity: "danger" as const,
          kind: "container_unhealthy",
          target: "core/proxy",
          detail: "Healthcheck failing",
          route: "/p/docker_compose",
        },
        {
          id: "edge:tls1",
          source: "edge_health",
          severity: "warning" as const,
          kind: "tls",
          target: "edge.example.com",
          detail: "Expires in 11d",
          route: "/p/edge_health",
        },
        {
          id: "storage:bak1",
          source: "storage_backup",
          severity: "warning" as const,
          kind: "backup",
          target: "pg-nightly",
          detail: "31h old",
          route: "/p/storage_backup",
        },
      ],
    }

    resetTestSdk({
      locale: "en",
      apiFetch: vi.fn(async () => extendedSnapshot),
    })

    const Page = plugin.routes![0].element
    const { unmount } = render(
      <MemoryRouter initialEntries={["/"]}>
        <Page pluginId="infra_overview" />
        <LocationProbe />
      </MemoryRouter>,
    )

    const domainCards = await screen.findByTestId("infra-domain-cards")
    const dockerCard = within(domainCards).getByTestId("domain-card-docker_compose")
    expect(dockerCard).toHaveTextContent("1 / 2")
    expect(dockerCard).toHaveTextContent("4 / 5")
    expect(dockerCard).toHaveTextContent("Read-only")
    expect(within(dockerCard).getByRole("link", { name: /Open/i })).toHaveAttribute("href", "/p/docker_compose")

    const edgeCard = within(domainCards).getByTestId("domain-card-edge_health")
    expect(edgeCard).toHaveTextContent("3 / 4")
    expect(edgeCard).toHaveTextContent("11d")
    expect(edgeCard).toHaveTextContent("1 / 2")
    expect(within(edgeCard).getByRole("link", { name: /Open/i })).toHaveAttribute("href", "/p/edge_health")

    const storageCard = within(domainCards).getByTestId("domain-card-storage_backup")
    expect(storageCard).toHaveTextContent("1 / 2")
    expect(storageCard).toHaveTextContent("1 / 1")
    expect(storageCard).toHaveTextContent("2 / 3")
    expect(storageCard).toHaveTextContent("1 stale")
    expect(within(storageCard).getByRole("link", { name: /Open/i })).toHaveAttribute("href", "/p/storage_backup")

    const attnStrip = screen.getByTestId("infra-attention-strip")
    expect(attnStrip).toHaveClass("border-danger/35")
    const dockerAttn = within(attnStrip).getByTestId("attention-item-docker:c1")
    expect(dockerAttn).toHaveTextContent("Critical")
    expect(dockerAttn).toHaveTextContent("Docker Compose")
    expect(dockerAttn).toHaveTextContent("core/proxy")
    expect(within(dockerAttn).getByRole("link")).toHaveAttribute("href", "/p/docker_compose")

    fireEvent.click(within(dockerAttn).getByText("core/proxy"))
    expect(screen.getByTestId("current-route")).toHaveTextContent("/p/docker_compose")

    unmount()

    resetTestSdk({
      locale: "zh",
      apiFetch: vi.fn(async () => extendedSnapshot),
    })

    const Widget = plugin.overviewWidgets![0].component
    render(
      <MemoryRouter>
        <Page pluginId="infra_overview" />
        <Widget pluginId="infra_overview" />
      </MemoryRouter>,
    )

    const zhCards = await screen.findByTestId("infra-domain-cards")
    expect(zhCards).toHaveTextContent("边缘健康")
    expect(zhCards).toHaveTextContent("存储与备份")
    expect(zhCards).toHaveTextContent("11天")
    expect(zhCards).toHaveTextContent("1 过期")
    expect(zhCards).toHaveTextContent("只读")

    const widget = await screen.findByTestId("infra-health-widget")
    const anomalies = within(widget).getByTestId("infra-widget-anomalies")
    expect(anomalies).toHaveTextContent("core/proxy")
    expect(anomalies).toHaveTextContent("edge.example.com")
    expect(anomalies).toHaveTextContent("pg-nightly")
    expect(within(anomalies).getAllByRole("link").map((el) => el.getAttribute("href"))).toEqual([
      "/p/docker_compose",
      "/p/edge_health",
      "/p/storage_backup",
    ])
  })

  it("hides unconfigured domain cards and widget noise, adapts grid columns, and shows dashes for zero storage totals", async () => {
    resetTestSdk({
      locale: "en",
      apiFetch: vi.fn(async () => ({
        ...mockSnapshot,
        providers: [
          ...mockSnapshot.providers,
          { id: "docker_compose", status: "unavailable", summary: "Not configured" },
          { id: "edge_health", status: "unavailable", summary: "Not configured" },
        ],
        docker: {
          configured: false,
          read_only: true,
          stacks_total: 0,
          stacks_healthy: 0,
          containers_total: 0,
          containers_running: 0,
          containers_unhealthy: 0,
          containers_exited: 0,
        },
        edge_health: {
          configured: false,
          targets_total: 0,
          targets_healthy: 0,
          targets_degraded: 0,
          targets_down: 0,
          certs_total: 0,
          certs_expiring_soon: 0,
          certs_expired: 0,
          dns_total: 0,
          dns_failing: 0,
          min_cert_days_remaining: null,
        },
        storage_backup: null,
      })),
    })

    const Page = plugin.routes![0].element
    const Widget = plugin.overviewWidgets![0].component
    const { unmount } = render(
      <MemoryRouter initialEntries={["/"]}>
        <Page pluginId="infra_overview" />
        <Widget pluginId="infra_overview" />
      </MemoryRouter>,
    )

    await screen.findByTestId("infra-summary-tiles")
    expect(screen.queryByTestId("infra-domain-cards")).toBeNull()
    const widget = await screen.findByTestId("infra-health-widget")
    expect(widget).not.toHaveTextContent("Docker Compose")
    expect(widget).not.toHaveTextContent("Not configured")
    unmount()

    resetTestSdk({
      locale: "zh",
      apiFetch: vi.fn(async () => ({
        ...mockSnapshot,
        providers: [
          ...mockSnapshot.providers,
          { id: "docker_compose", status: "unavailable", summary: "Not configured" },
          { id: "storage_backup", status: "healthy", summary: "0/0 mounts, 0/0 pools, 0/0 fresh" },
        ],
        docker: {
          configured: false,
          read_only: true,
          stacks_total: 0,
          stacks_healthy: 0,
          containers_total: 0,
          containers_running: 0,
          containers_unhealthy: 0,
          containers_exited: 0,
        },
        edge_health: null,
        storage_backup: {
          configured: true,
          mounts_total: 0,
          mounts_healthy: 0,
          mounts_unhealthy: 0,
          pools_total: 0,
          pools_degraded: 0,
          backups_total: 0,
          backups_fresh: 0,
          backups_stale: 0,
          backups_failed: 0,
        },
      })),
    })

    const { unmount: unmountSingle } = render(
      <MemoryRouter initialEntries={["/"]}>
        <Page pluginId="infra_overview" />
      </MemoryRouter>,
    )

    const singleGrid = await screen.findByTestId("infra-domain-cards")
    expect(singleGrid).toHaveClass("grid-cols-1")
    expect(singleGrid).not.toHaveClass("md:grid-cols-2")
    expect(screen.queryByTestId("domain-card-docker_compose")).toBeNull()
    const storageCard = within(singleGrid).getByTestId("domain-card-storage_backup")
    expect(storageCard).not.toHaveTextContent("0 / 0")
    expect(storageCard).not.toHaveTextContent("0/0")
    expect(storageCard.querySelectorAll("div.text-sm")).toHaveLength(3)
    expect(Array.from(storageCard.querySelectorAll("div.text-sm")).map((el) => el.textContent)).toEqual([
      "—",
      "—",
      "—",
    ])
    const storageMetricsGrid = storageCard.querySelector(".grid") as HTMLElement
    expect(within(storageMetricsGrid).queryByText("健康")).toBeNull()
    expect(within(storageMetricsGrid).queryByText("正常")).toBeNull()
    unmountSingle()

    resetTestSdk({
      locale: "en",
      apiFetch: vi.fn(async () => ({
        ...mockSnapshot,
        docker: {
          configured: true,
          read_only: true,
          stacks_total: 1,
          stacks_healthy: 1,
          containers_total: 2,
          containers_running: 2,
          containers_unhealthy: 0,
          containers_exited: 0,
        },
        edge_health: {
          configured: true,
          targets_total: 1,
          targets_healthy: 1,
          targets_degraded: 0,
          targets_down: 0,
          certs_total: 1,
          certs_expiring_soon: 0,
          certs_expired: 0,
          dns_total: 1,
          dns_failing: 0,
          min_cert_days_remaining: 30,
        },
        storage_backup: {
          configured: false,
          mounts_total: 0,
          mounts_healthy: 0,
          mounts_unhealthy: 0,
          pools_total: 0,
          pools_degraded: 0,
          backups_total: 0,
          backups_fresh: 0,
          backups_stale: 0,
          backups_failed: 0,
        },
      })),
    })

    render(
      <MemoryRouter initialEntries={["/"]}>
        <Page pluginId="infra_overview" />
      </MemoryRouter>,
    )

    const twoGrid = await screen.findByTestId("infra-domain-cards")
    expect(twoGrid).toHaveClass("md:grid-cols-2")
    expect(twoGrid).not.toHaveClass("xl:grid-cols-3")
    expect(screen.getByTestId("domain-card-docker_compose")).toBeInTheDocument()
    expect(screen.getByTestId("domain-card-edge_health")).toBeInTheDocument()
    expect(screen.queryByTestId("domain-card-storage_backup")).toBeNull()
  })

  it("renders App Sync / 同步异常 for ArgoCD attention and omits duplicate kind badge when kind matches source", async () => {
    const argoAttentionSnapshot = {
      ...mockSnapshot,
      attention_items: [
        {
          id: "argocd-app:web-prod",
          source: "gitops_argocd",
          severity: "danger" as const,
          kind: "argocd_app",
          target: "web-prod",
          count: 1,
          detail: "OutOfSync / Degraded",
          route: "/p/gitops_argocd",
        },
        {
          id: "argocd-dup:core",
          source: "gitops_argocd",
          severity: "warning" as const,
          kind: "gitops",
          target: "core-infra",
          detail: "Syncing",
          route: "/p/gitops_argocd",
        },
      ],
    }

    resetTestSdk({
      locale: "en",
      apiFetch: vi.fn(async () => argoAttentionSnapshot),
    })

    const Page = plugin.routes![0].element
    const { unmount } = render(
      <MemoryRouter initialEntries={["/"]}>
        <Page pluginId="infra_overview" />
      </MemoryRouter>,
    )

    const enStrip = await screen.findByTestId("infra-attention-strip")
    const enArgoItem = within(enStrip).getByTestId("attention-item-argocd-app:web-prod")
    expect(enArgoItem).toHaveTextContent("GitOps")
    expect(enArgoItem).toHaveTextContent("App Sync")
    const enArgoBadges = enArgoItem.querySelectorAll("[data-tone]")
    expect(enArgoBadges).toHaveLength(2)
    expect(enArgoBadges[0]).toHaveTextContent("GitOps")
    expect(enArgoBadges[1]).toHaveTextContent("App Sync")

    const enDupItem = within(enStrip).getByTestId("attention-item-argocd-dup:core")
    const enDupBadges = enDupItem.querySelectorAll("[data-tone]")
    expect(enDupBadges).toHaveLength(1)
    expect(enDupBadges[0]).toHaveTextContent("GitOps")

    unmount()

    resetTestSdk({
      locale: "zh",
      apiFetch: vi.fn(async () => argoAttentionSnapshot),
    })

    render(
      <MemoryRouter initialEntries={["/"]}>
        <Page pluginId="infra_overview" />
      </MemoryRouter>,
    )

    const zhStrip = await screen.findByTestId("infra-attention-strip")
    const zhArgoItem = within(zhStrip).getByTestId("attention-item-argocd-app:web-prod")
    expect(zhArgoItem).toHaveTextContent("GitOps")
    expect(zhArgoItem).toHaveTextContent("同步异常")
    const zhArgoBadges = zhArgoItem.querySelectorAll("[data-tone]")
    expect(zhArgoBadges).toHaveLength(2)
    expect(zhArgoBadges[0]).toHaveTextContent("GitOps")
    expect(zhArgoBadges[1]).toHaveTextContent("同步异常")

    const zhDupItem = within(zhStrip).getByTestId("attention-item-argocd-dup:core")
    expect(zhDupItem.querySelectorAll("[data-tone]")).toHaveLength(1)
  })

  it("aligns host, guest, and nested k8s rows with fixed topology metric columns even when ratios are null", async () => {
    const topologySnapshot = {
      ...mockSnapshot,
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
              vmid: 205,
              kind: "lxc",
              name: "dns-edge",
              status: "stopped",
              cpu_ratio: null,
              mem_ratio: null,
              k8s_node: null,
              k8s_node_detail: null,
            },
          ],
        },
      ],
    }

    resetTestSdk({
      locale: "en",
      apiFetch: vi.fn(async () => topologySnapshot),
    })

    const Page = plugin.routes![0].element
    render(
      <MemoryRouter initialEntries={["/"]}>
        <Page pluginId="infra_overview" />
      </MemoryRouter>,
    )

    const topology = await screen.findByTestId("infra-topology")
    const hostRow = topology.querySelector('[data-topology-row="host"]') as HTMLElement
    const guestRows = Array.from(topology.querySelectorAll('[data-topology-row="guest"]')) as HTMLElement[]
    const k8sRow = topology.querySelector('[data-topology-row="k8s"]') as HTMLElement

    expect(hostRow).not.toBeNull()
    expect(guestRows).toHaveLength(2)
    expect(k8sRow).not.toBeNull()

    expect(hostRow).toHaveTextContent("· 2 guests")
    const hostStatusSlot = hostRow.querySelector("[data-topology-status]") as HTMLElement
    expect(hostStatusSlot).not.toBeNull()
    expect(hostStatusSlot.querySelector('[data-status="online"]')).not.toBeNull()

    for (const row of [hostRow, ...guestRows, k8sRow]) {
      expect(row.querySelector('[data-topology-bar="cpu"]')).not.toBeNull()
      expect(row.querySelector('[data-topology-bar="mem"]')).not.toBeNull()
      expect(row.querySelector("[data-topology-status]")).not.toBeNull()
    }

    const nullMetricsGuest = guestRows[1]
    expect(nullMetricsGuest).toHaveTextContent("205")
    expect(nullMetricsGuest).toHaveTextContent("LXC")
    expect(nullMetricsGuest.querySelector('[data-topology-bar="cpu"]')).not.toBeNull()
    expect(nullMetricsGuest.querySelector('[data-topology-bar="mem"]')).not.toBeNull()
    expect(nullMetricsGuest).toHaveTextContent("—")

    for (const guestRow of guestRows) {
      const kindBadge = guestRow.querySelector("[data-tone='neutral']")
      expect(kindBadge).toHaveClass("w-[3.25rem]")
      const leftGrid = guestRow.querySelector(".grid")
      expect(leftGrid).toHaveClass("grid-cols-[2.25rem_3.25rem_minmax(0,1fr)]")
      expect(guestRow.querySelector("[data-topology-name]")).not.toBeNull()
    }

    expect(k8sRow).toHaveClass("px-3.5")
    expect(k8sRow).not.toHaveClass("pl-9")
    expect(k8sRow.querySelector(".grid")).toHaveClass("grid-cols-[2.25rem_3.25rem_minmax(0,1fr)]")
    expect(k8sRow.querySelector("[data-topology-name]")).toHaveTextContent("node-01")
    expect(k8sRow.querySelector("[data-topology-name]")).toHaveClass("min-w-0", "flex-1", "truncate")
  })

  it("deep-links KPI alert tile, K8s/Argo tiles, topology guests/nodes, mobile metrics, catalog, and ZH attention phrases", async () => {
    const waveBSnapshot = {
      ...mockSnapshot,
      providers: [
        mockSnapshot.providers[0],
        mockSnapshot.providers[1],
        {
          id: "observability",
          status: "healthy",
          summary: "2 firing, 1 silenced",
          metrics: { firing: 2, silenced: 1, meta: 2 },
        },
        {
          id: "gitops_argocd",
          status: "healthy",
          summary: "34/34 synced, 33/34 healthy",
          metrics: { synced: 34, healthy: 33, total: 34, out_of_sync: 0, degraded: 1 },
        },
      ],
      kubernetes: {
        nodes_ready: 1,
        nodes_total: 1,
        pods_running: 62,
        pods_total: 97,
        pods_succeeded: 33,
        pods_failed: 2,
        pods_unhealthy: 2,
        warning_events: 4,
        restarting_pods: 0,
      },
      alerts: { firing: 2, silenced: 1, meta: 2 },
      argocd: { total: 34, synced: 34, healthy: 33, out_of_sync: 0, degraded: 1 },
      topology: [
        {
          host: "pve",
          status: "online",
          cpu_ratio: 0.24,
          mem_ratio: 0.92,
          guests: [
            {
              vmid: 102,
              kind: "qemu",
              name: "homelab-k3s-01",
              status: "running",
              cpu_ratio: 0.35,
              mem_ratio: 0.85,
              k8s_node: "homelab-k3s-01",
              k8s_node_detail: {
                name: "homelab-k3s-01",
                ready: true,
                pods_running: 62,
                pods_total: 97,
                cpu_ratio: 0.35,
                mem_ratio: 0.85,
              },
            },
            {
              vmid: 104,
              kind: "qemu",
              name: "backup-vm",
              status: "stopped",
              cpu_ratio: null,
              mem_ratio: null,
              k8s_node: null,
              k8s_node_detail: null,
            },
          ],
        },
      ],
      attention_items: [
        {
          id: "alert:job-1",
          source: "observability",
          severity: "danger" as const,
          kind: "alert",
          target: "batch/KubeJobFailed · job-1",
          detail: "Job failed to complete.",
          route: "/p/observability?tab=alerts",
        },
        {
          id: "k8s-pod:default/api-1",
          source: "kubernetes",
          severity: "danger" as const,
          kind: "pod_unhealthy",
          target: "default/api-1",
          detail: "Failed",
          route: "/p/kubernetes?tab=pods&ns=default&q=api-1",
        },
        {
          id: "argocd-app:web-1",
          source: "gitops_argocd",
          severity: "danger" as const,
          kind: "argocd_app",
          target: "web-1",
          detail: "Synced / Degraded",
          route: "/p/gitops_argocd?app=web-1",
        },
        {
          id: "argocd-app:web-2",
          source: "gitops_argocd",
          severity: "warning" as const,
          kind: "argocd_app",
          target: "web-2",
          detail: "OutOfSync / Healthy",
          route: "/p/gitops_argocd?app=web-2",
        },
        {
          id: "argocd-app:web-3",
          source: "gitops_argocd",
          severity: "danger" as const,
          kind: "argocd_app",
          target: "web-3",
          detail: "OutOfSync / Degraded",
          route: "/p/gitops_argocd?app=web-3",
        },
        {
          id: "argocd-app:web-4",
          source: "gitops_argocd",
          severity: "danger" as const,
          kind: "argocd_app",
          target: "web-4",
          detail: "Synced / Missing",
          route: "/p/gitops_argocd?app=web-4",
        },
        {
          id: "pve-mem:pve",
          source: "proxmox",
          severity: "danger" as const,
          kind: "node_memory",
          target: "pve",
          detail: "92.0% memory",
          route: "/p/proxmox?node=pve",
        },
        {
          id: "pve-storage:pve/local",
          source: "proxmox",
          severity: "warning" as const,
          kind: "storage_pool",
          target: "pve/local",
          detail: "85.0% used",
          route: "/p/proxmox?node=pve",
        },
      ],
      catalog: [
        {
          id: "svc-album",
          name: "Immich",
          category: "Media",
          status: "healthy",
          summary: "1/1 Ready",
          workload_ref: "Deployment/media/immich",
          proxmox_vmid: null,
          links: [
            { label: "Album", href: "https://album.example.com" },
            { label: "Media", href: "https://media.example.com" },
          ],
        },
        {
          id: "svc-tools",
          name: "Fallback Svc",
          category: "Tools",
          status: "healthy",
          summary: "1/1 Ready",
          workload_ref: "simple-ref",
          proxmox_vmid: null,
          links: [
            { label: "Sync", href: "https://sync.example.com" },
            { label: "Listen", href: "https://listen.example.com" },
            { label: "Admin", href: "https://admin.example.com" },
          ],
        },
        {
          id: "svc-static",
          name: "Static Note",
          category: "Monitoring",
          status: "unknown",
          summary: "Workload unavailable",
          workload_ref: null,
          proxmox_vmid: null,
          links: [],
        },
      ],
    }

    resetTestSdk({
      locale: "zh",
      apiFetch: vi.fn(async () => waveBSnapshot),
    })

    const Page = plugin.routes![0].element
    render(
      <MemoryRouter initialEntries={["/"]}>
        <Page pluginId="infra_overview" />
        <LocationProbe />
      </MemoryRouter>,
    )

    const kpis = await screen.findByTestId("infra-summary-tiles")
    expect(kpis).toHaveTextContent("2 失败")
    const argoTile = screen.getByText("GitOps 同步").closest("[data-tile-tone]")
    expect(argoTile).toHaveAttribute("data-tile-tone", "warning")
    expect(argoTile).toHaveTextContent("33/34 健康 · 1 降级")

    fireEvent.click(screen.getByText("活跃告警"))
    expect(screen.getByTestId("current-route")).toHaveTextContent("/p/observability?tab=alerts")

    const attnStrip = screen.getByTestId("infra-attention-strip")
    expect(attnStrip).toHaveTextContent("任务执行失败")
    expect(attnStrip).toHaveTextContent("失败")
    expect(attnStrip).toHaveTextContent("已同步 · 降级")
    expect(attnStrip).toHaveTextContent("未同步 · 健康")
    expect(attnStrip).toHaveTextContent("未同步 · 降级")
    expect(attnStrip).toHaveTextContent("已同步 · 缺失")
    expect(attnStrip).toHaveTextContent("内存 92.0%")
    expect(attnStrip).toHaveTextContent("已用 85.0%")

    const alertAttn = within(attnStrip).getByTestId("attention-item-alert:job-1")
    expect(within(alertAttn).getByRole("link")).toHaveAttribute("href", "/p/observability?tab=alerts")
    fireEvent.click(within(alertAttn).getByText("batch/KubeJobFailed · job-1"))
    expect(screen.getByTestId("current-route")).toHaveTextContent("/p/observability?tab=alerts")

    const podAttn = within(attnStrip).getByTestId("attention-item-k8s-pod:default/api-1")
    expect(within(podAttn).getByRole("link")).toHaveAttribute(
      "href",
      "/p/kubernetes?tab=pods&ns=default&q=api-1",
    )

    const topology = screen.getByTestId("infra-topology")
    const hostRow = topology.querySelector('[data-topology-row="host"]') as HTMLElement
    const guestRows = Array.from(topology.querySelectorAll('[data-topology-row="guest"]')) as HTMLElement[]
    const k8sRow = topology.querySelector('[data-topology-row="k8s"]') as HTMLElement

    const hostMobileBadge = hostRow.querySelector("[data-topology-mobile-metrics]")
    expect(hostMobileBadge).toHaveTextContent("CPU 24% · 内存 92%")
    expect(hostMobileBadge).toHaveClass("text-danger-ink")

    const runningGuestBadge = guestRows[0].querySelector("[data-topology-mobile-metrics]")
    expect(runningGuestBadge).toHaveTextContent("CPU 35% · 内存 85%")
    expect(runningGuestBadge).toHaveClass("text-warning-ink")
    expect(guestRows[1].querySelector("[data-topology-mobile-metrics]")).toBeNull()

    fireEvent.click(guestRows[0])
    expect(screen.getByTestId("current-route")).toHaveTextContent("/p/proxmox?vmid=102")

    fireEvent.click(k8sRow)
    expect(screen.getByTestId("current-route")).toHaveTextContent("/p/kubernetes?tab=nodes")

    const catalog = screen.getByTestId("infra-catalog")
    expect(catalog).toHaveTextContent("媒体")
    expect(catalog).toHaveTextContent("工具")
    expect(catalog).toHaveTextContent("监控")
    expect(catalog).toHaveTextContent("相册")
    expect(catalog).toHaveTextContent("同步")
    expect(catalog).toHaveTextContent("收听")
    expect(catalog).toHaveTextContent("管理")

    fireEvent.click(within(catalog).getByText("Fallback Svc"))
    expect(screen.getByTestId("current-route")).toHaveTextContent("/p/kubernetes?q=Fallback%20Svc")

    const staticRow = catalog.querySelector('[data-catalog-row="svc-static"]') as HTMLElement
    expect(staticRow).not.toHaveAttribute("role", "link")
  })

  it("shows pods_unhealthy warning tone on K8s Pods tile when pods_failed is zero", async () => {
    resetTestSdk({
      locale: "en",
      apiFetch: vi.fn(async () => ({
        ...mockSnapshot,
        kubernetes: {
          nodes_ready: 1,
          nodes_total: 1,
          pods_running: 10,
          pods_total: 12,
          pods_succeeded: 0,
          pods_failed: 0,
          pods_unhealthy: 2,
          warning_events: 0,
          restarting_pods: 0,
        },
      })),
    })

    const Page = plugin.routes![0].element
    render(
      <MemoryRouter initialEntries={["/"]}>
        <Page pluginId="infra_overview" />
      </MemoryRouter>,
    )

    await screen.findByTestId("infra-summary-tiles")
    const k8sTile = screen.getByText("K8s Pods").closest("[data-tile-tone]")
    expect(k8sTile).toHaveAttribute("data-tile-tone", "warning")
    expect(k8sTile).toHaveTextContent("1/1 nodes · 2 unhealthy")
  })
})
