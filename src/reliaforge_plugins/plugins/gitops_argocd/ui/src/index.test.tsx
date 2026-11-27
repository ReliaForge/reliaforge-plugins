import { fireEvent, render, screen } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import plugin from "./index"
import { resetTestSdk } from "./test/setup"

describe("gitops_argocd plugin UI", () => {
  beforeEach(() => {
    resetTestSdk()
  })

  it("exports valid v1 plugin descriptor with meta", () => {
    expect(plugin.apiVersion).toBe("v1")
    expect(plugin.id).toBe("gitops_argocd")
    expect(plugin.meta?.name).toBe("GitOps")
    expect(plugin.meta?.nameZh).toBe("GitOps")
    expect(plugin.routes).toHaveLength(1)
  })

  it("renders unconfigured state cleanly", async () => {
    resetTestSdk({
      apiFetch: vi.fn(async () => ({
        configured: false,
        read_only: true,
        argocd_web_url: "",
        applications: [],
      })),
    })
    const Page = plugin.routes![0].element
    render(<Page pluginId="gitops_argocd" />)
    expect(await screen.findByTestId("empty-state")).toHaveTextContent("Argo CD not configured")
  })

  it("renders header meta summary with deviation badge, Sheet resource tree, and RowActions sync for OutOfSync apps", async () => {
    const apiFetch = vi.fn(async (path: string, options?: { method?: string; body?: unknown }) => {
      if (path === "/plugins/gitops_argocd/applications") {
        return {
          configured: true,
          read_only: false,
          argocd_web_url: "https://argo.example.com",
          applications: [
            {
              name: "monitoring",
              project: "platform",
              namespace: "monitoring",
              sync_status: "OutOfSync",
              health_status: "Healthy",
              revision: "abc1234def",
              self_heal: true,
              prune: false,
              out_of_sync_count: 1,
              web_url: "https://argo.example.com/applications/monitoring",
              allowed_actions: ["refresh", "hard_refresh", "sync"],
            },
          ],
        }
      }
      if (path === "/plugins/gitops_argocd/applications/monitoring") {
        return {
          name: "monitoring",
          project: "platform",
          namespace: "monitoring",
          sync_status: "OutOfSync",
          health_status: "Healthy",
          revision: "abc1234def",
          self_heal: true,
          prune: false,
          out_of_sync_count: 1,
          web_url: "https://argo.example.com/applications/monitoring",
          allowed_actions: ["refresh", "hard_refresh", "sync"],
          resources: [
            { kind: "Deployment", namespace: "monitoring", name: "prometheus", status: "OutOfSync", health: "Healthy" },
          ],
        }
      }
      if (path === "/plugins/gitops_argocd/applications/monitoring/actions/preview" && options?.method === "POST") {
        return {
          token: "example-token-placeholder",
          action_id: "sync",
          target: "monitoring",
          risk: "reversible",
          summary: "Sync Argo CD application monitoring",
          warnings: [],
          expires_at: "2026-11-27T12:10:00Z",
        }
      }
      if (path === "/plugins/gitops_argocd/applications/monitoring/actions/execute" && options?.method === "POST") {
        return {
          audit_id: "aud-0002",
          action_id: "sync",
          target: "monitoring",
          status: "succeeded",
          message: "Sync triggered",
          details: {},
        }
      }
      throw new Error(`Unexpected call: ${path}`)
    })
    resetTestSdk({ apiFetch })

    const Page = plugin.routes![0].element
    render(<Page pluginId="gitops_argocd" />)

    expect(await screen.findByTestId("argocd-apps-table")).toHaveTextContent("monitoring")
    const meta = screen.getByTestId("page-header-meta")
    expect(meta).toHaveTextContent("0/1 synced")
    expect(meta).toHaveTextContent("1/1 healthy")
    expect(meta).toHaveTextContent("1 Out of Sync")
    expect(screen.queryByTestId("argocd-stat-grid")).toBeNull()

    fireEvent.click(screen.getByRole("button", { name: "Resource Tree" }))
    expect(await screen.findByTestId("argocd-tree-drawer")).toHaveTextContent("prometheus")
    fireEvent.click(screen.getByRole("button", { name: "Close" }))

    fireEvent.click(screen.getByRole("button", { name: "Sync" }))
    expect(await screen.findByRole("dialog")).toHaveTextContent("Sync Argo CD application monitoring")

    fireEvent.click(screen.getByText("Execute"))
    expect(await screen.findByTestId("argocd-action-notice")).toHaveTextContent("aud-0002")
  })

  it("moves Sync into More menu when already Synced and closes dialog on blocked execute", async () => {
    const apiFetch = vi.fn(async (path: string, options?: { method?: string }) => {
      if (path === "/plugins/gitops_argocd/applications") {
        return {
          configured: true,
          read_only: false,
          argocd_web_url: "https://argo.example.com",
          applications: [
            {
              name: "core",
              project: "platform",
              namespace: "kube-system",
              sync_status: "Synced",
              health_status: "Healthy",
              revision: "def5678",
              self_heal: false,
              prune: false,
              out_of_sync_count: 0,
              web_url: "",
              allowed_actions: ["sync"],
            },
          ],
        }
      }
      if (path === "/plugins/gitops_argocd/applications/core/actions/preview" && options?.method === "POST") {
        return {
          token: "example-token-placeholder",
          action_id: "sync",
          target: "core",
          risk: "reversible",
          summary: "Sync core",
          warnings: [],
          expires_at: "2026-11-27T12:10:00Z",
        }
      }
      if (path === "/plugins/gitops_argocd/applications/core/actions/execute" && options?.method === "POST") {
        return {
          audit_id: "aud-0009",
          action_id: "sync",
          target: "core",
          status: "blocked",
          message: "Blocked by policy",
          details: {},
        }
      }
      throw new Error(`Unexpected call: ${path}`)
    })
    resetTestSdk({ apiFetch })

    const Page = plugin.routes![0].element
    render(<Page pluginId="gitops_argocd" />)

    const table = await screen.findByTestId("argocd-apps-table")
    expect(table).not.toHaveTextContent("Manual")
    expect(screen.queryByRole("button", { name: "Sync" })).toBeNull()

    fireEvent.click(screen.getByRole("button", { name: "More actions" }))
    expect(screen.getByRole("menuitem", { name: "Refresh" })).toBeDisabled()
    fireEvent.click(screen.getByRole("menuitem", { name: "Sync" }))
    expect(await screen.findByRole("dialog")).toHaveTextContent("Sync core")

    fireEvent.click(screen.getByText("Execute"))
    const alert = await screen.findByRole("alert")
    expect(alert).toHaveTextContent("Blocked by policy")
    expect(alert).toHaveTextContent("aud-0009")
    expect(screen.queryByRole("dialog")).toBeNull()
  })

  it("renders Chinese locale and disables menu actions for non-allowlisted apps", async () => {
    const apiFetch = vi.fn(async (path: string) => {
      if (path === "/plugins/gitops_argocd/applications") {
        return {
          configured: true,
          read_only: true,
          argocd_web_url: "https://argo.example.com",
          applications: [
            {
              name: "ingress",
              project: "infra",
              namespace: "kube-system",
              sync_status: "OutOfSync",
              health_status: "Degraded",
              revision: "12345678abcd",
              self_heal: false,
              prune: true,
              out_of_sync_count: 2,
              web_url: "",
              allowed_actions: [],
            },
          ],
        }
      }
      throw new Error(`Unexpected call: ${path}`)
    })
    resetTestSdk({ locale: "zh", apiFetch })

    const Page = plugin.routes![0].element
    render(<Page pluginId="gitops_argocd" />)

    const table = await screen.findByTestId("argocd-apps-table")
    expect(table).toHaveTextContent("ingress")
    const meta = screen.getByTestId("page-header-meta")
    expect(meta).toHaveTextContent("只读")
    expect(meta).toHaveTextContent("1 未同步")
    expect(meta).toHaveTextContent("1 需关注")
    expect(table.querySelector('[data-tone="warning"]')).toBeNull()
    expect(screen.queryByRole("button", { name: "同步" })).toBeNull()

    fireEvent.click(screen.getByRole("button", { name: "More actions" }))
    expect(screen.getByRole("menuitem", { name: "刷新" })).toBeDisabled()
    expect(screen.getByRole("menuitem", { name: "强制刷新" })).toBeDisabled()
    expect(screen.getByRole("menuitem", { name: "同步" })).toBeDisabled()
  })
})
