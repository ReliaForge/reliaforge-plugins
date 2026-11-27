import { fireEvent, render, screen, waitFor } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import plugin from "./index"
import { resetTestSdk } from "./test/setup"

describe("ops_audit plugin UI", () => {
  beforeEach(() => {
    resetTestSdk()
  })

  it("exports valid v1 plugin descriptor", () => {
    expect(plugin.apiVersion).toBe("v1")
    expect(plugin.id).toBe("ops_audit")
    expect(plugin.routes).toHaveLength(1)
    expect(plugin.routes?.[0].path).toBe("")
  })

  it("renders memory fallback warning, summary bar, entries, and inspects detail", async () => {
    const apiFetch = vi.fn(async (path: string) => {
      if (path === "/plugins/ops_audit/summary") {
        return {
          persistent: false,
          total_entries: 1,
          last_24h: { total: 1, succeeded: 1, failed: 0, blocked: 0 },
        }
      }
      if (path.startsWith("/plugins/ops_audit/entries?")) {
        return {
          total: 1,
          entries: [
            {
              id: "aud-0001",
              occurred_at: "2026-11-27T12:00:00Z",
              actor: "operator",
              plugin_id: "kubernetes",
              action_id: "rollout_restart",
              target: "deployment/default/web",
              risk: "reversible",
              status: "succeeded",
              summary: "Restarted deployment default/web",
              metadata: { reason: "config-update" },
            },
          ],
        }
      }
      if (path === "/plugins/ops_audit/entries/aud-0001") {
        return {
          id: "aud-0001",
          occurred_at: "2026-11-27T12:00:00Z",
          actor: "operator",
          plugin_id: "kubernetes",
          action_id: "rollout_restart",
          target: "deployment/default/web",
          risk: "reversible",
          status: "succeeded",
          summary: "Restarted deployment default/web",
          metadata: { reason: "config-update", verified: true },
        }
      }
      throw new Error(`Unexpected path: ${path}`)
    })
    resetTestSdk({ apiFetch })

    const Page = plugin.routes![0].element
    render(<Page pluginId="ops_audit" />)

    expect(await screen.findByTestId("audit-memory-warning")).toBeInTheDocument()
    expect(screen.getByTestId("audit-summary-bar")).toHaveTextContent("Memory Fallback")
    expect(screen.getByTestId("audit-entries-table")).toHaveTextContent("deployment/default/web")

    fireEvent.click(screen.getByText("deployment/default/web"))
    expect(await screen.findByTestId("audit-entry-detail")).toHaveTextContent("verified")
  })

  it("renders Chinese locale and error retry state", async () => {
    const apiFetch = vi.fn(async () => {
      throw new Error("audit offline")
    })
    resetTestSdk({ locale: "zh", apiFetch })

    const Page = plugin.routes![0].element
    render(<Page pluginId="ops_audit" />)

    expect(await screen.findByTestId("error-state")).toHaveTextContent("审计日志加载失败")
    expect(screen.getByTestId("error-state")).toHaveTextContent("audit offline")
  })
})
