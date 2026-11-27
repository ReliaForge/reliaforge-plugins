import { fireEvent, render, screen, waitFor } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import plugin from "./index"
import { resetTestSdk } from "./test/setup"

describe("ops_audit plugin UI", () => {
  beforeEach(() => {
    resetTestSdk()
  })

  it("exports valid v1 plugin descriptor with meta", () => {
    expect(plugin.apiVersion).toBe("v1")
    expect(plugin.id).toBe("ops_audit")
    expect(plugin.meta?.name).toBe("Audit")
    expect(plugin.meta?.nameZh).toBe("审计")
    expect(plugin.routes).toHaveLength(1)
    expect(plugin.routes?.[0].path).toBe("")
  })

  it("renders memory fallback warning, 4 KPI tiles without storage mode, instant toolbar filters, and Sheet detail", async () => {
    const apiFetch = vi.fn(async (path: string) => {
      if (path === "/plugins/ops_audit/summary") {
        return {
          persistent: false,
          total_entries: 5,
          last_24h: { total: 2, succeeded: 1, failed: 1, blocked: 0 },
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
    const headerMeta = screen.getByTestId("page-header-meta")
    expect(headerMeta).toHaveTextContent("24h 2 actions")
    expect(headerMeta).toHaveTextContent("1 failed")

    const summaryBar = screen.getByTestId("audit-summary-bar")
    expect(summaryBar).not.toHaveTextContent("Memory Fallback")
    expect(summaryBar).not.toHaveTextContent("Persistent SQLite")
    expect(screen.getAllByTestId("stat-tile")).toHaveLength(4)

    expect(screen.getByTestId("audit-entries-table")).toHaveTextContent("deployment/default/web")
    expect(screen.queryByRole("button", { name: "Apply" })).toBeNull()
    expect(screen.queryByRole("button", { name: "Reset" })).toBeNull()

    fireEvent.change(screen.getByLabelText("Plugin"), { target: { value: "kubernetes" } })
    await waitFor(() => {
      expect(apiFetch.mock.calls.some(([p]) => String(p).includes("plugin=kubernetes"))).toBe(true)
    })
    expect(screen.getByRole("button", { name: "Reset" })).toBeInTheDocument()

    fireEvent.change(screen.getByLabelText("Actor"), { target: { value: "alice" } })
    await waitFor(() => {
      expect(apiFetch.mock.calls.some(([p]) => String(p).includes("actor=alice"))).toBe(true)
    })

    fireEvent.click(screen.getByRole("button", { name: "Reset" }))
    await waitFor(() => {
      expect(screen.queryByRole("button", { name: "Reset" })).toBeNull()
    })

    fireEvent.click(screen.getByText("deployment/default/web"))
    const sheet = await screen.findByTestId("audit-entry-detail")
    expect(sheet).toHaveAttribute("role", "dialog")
    expect(sheet).toHaveTextContent("verified")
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
