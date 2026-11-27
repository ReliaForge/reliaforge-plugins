import { fireEvent, render, screen } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import plugin from "./index"
import { resetTestSdk } from "./test/setup"

describe("gitops_argocd plugin UI", () => {
  beforeEach(() => {
    resetTestSdk()
  })

  it("exports valid v1 plugin descriptor", () => {
    expect(plugin.apiVersion).toBe("v1")
    expect(plugin.id).toBe("gitops_argocd")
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
    expect(await screen.findByTestId("empty-state")).toHaveTextContent("Argo CD connector not configured")
  })

  it("inspects resource tree and executes sync via preview confirmation", async () => {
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

    fireEvent.click(screen.getByText("Resource Tree"))
    expect(await screen.findByTestId("argocd-tree-drawer")).toHaveTextContent("prometheus")
    fireEvent.click(screen.getByRole("button", { name: "Close" }))

    fireEvent.click(screen.getByRole("button", { name: "Sync" }))
    expect(await screen.findByRole("dialog")).toHaveTextContent("Sync Argo CD application monitoring")

    fireEvent.click(screen.getByText("Execute"))
    expect(await screen.findByTestId("argocd-action-notice")).toHaveTextContent("aud-0002")
  })
})
