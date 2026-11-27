import { fireEvent, render, screen } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import plugin from "./index"
import { resetTestSdk } from "./test/setup"

describe("proxmox plugin UI", () => {
  beforeEach(() => {
    resetTestSdk()
  })

  it("exports valid v1 plugin descriptor with meta", () => {
    expect(plugin.apiVersion).toBe("v1")
    expect(plugin.id).toBe("proxmox")
    expect(plugin.meta?.name).toBe("Proxmox VE")
    expect(plugin.meta?.nameZh).toBe("Proxmox VE")
    expect(plugin.routes).toHaveLength(1)
  })

  it("renders unconfigured state cleanly", async () => {
    resetTestSdk({
      apiFetch: vi.fn(async () => ({
        configured: false,
        read_only: true,
        console_web_url: "",
        nodes: [],
        counts: { vms_running: 0, vms_total: 0, lxcs_running: 0, lxcs_total: 0 },
      })),
    })
    const Page = plugin.routes![0].element
    render(<Page pluginId="proxmox" />)
    expect(await screen.findByTestId("empty-state")).toHaveTextContent("Proxmox not configured")
  })

  it("renders guests with QEMU allocated disk, RowActions menu, unified Sheet, tasks Sheet, and syslog", async () => {
    const apiFetch = vi.fn(async (path: string, options?: { method?: string }) => {
      if (path === "/plugins/proxmox/overview") {
        return {
          configured: true,
          read_only: false,
          console_web_url: "https://pve.example.com:8006",
          nodes: [
            {
              node: "pve-01",
              status: "online",
              cpu_ratio: 0.12,
              max_cpu: 16,
              mem_used_bytes: 16000000000,
              mem_total_bytes: 32000000000,
              uptime_seconds: 86400,
              pve_version: "9.1.1",
            },
          ],
          counts: { vms_running: 1, vms_total: 1, lxcs_running: 1, lxcs_total: 1 },
        }
      }
      if (path === "/plugins/proxmox/nodes/pve-01/guests") {
        return {
          node: "pve-01",
          guests: [
            {
              vmid: 102,
              kind: "qemu",
              name: "cluster-01",
              status: "running",
              cpu_ratio: 0.08,
              cpus: 8,
              mem_used_bytes: 8000000000,
              mem_total_bytes: 16000000000,
              disk_used_bytes: 0,
              disk_total_bytes: 64 * 1024 ** 3,
              uptime_seconds: 86400,
              tags: ["k3s"],
              allowed_actions: ["shutdown", "reboot", "stop"],
              terminal_available: false,
              console_url: "https://pve.example.com:8006/#v1:0:=qemu/102",
            },
            {
              vmid: 105,
              kind: "lxc",
              name: "ingress-proxy",
              status: "running",
              cpu_ratio: 0.02,
              cpus: 2,
              mem_used_bytes: 512000000,
              mem_total_bytes: 2048000000,
              disk_used_bytes: 2 * 1024 ** 3,
              disk_total_bytes: 16 * 1024 ** 3,
              uptime_seconds: 43200,
              tags: ["edge"],
              allowed_actions: ["reboot"],
              terminal_available: true,
              console_url: "https://pve.example.com:8006/#v1:0:=lxc/105",
            },
          ],
        }
      }
      if (path === "/plugins/proxmox/nodes/pve-01/storage") {
        return {
          node: "pve-01",
          storages: [
            {
              storage: "fast-vm",
              type: "lvmthin",
              active: true,
              used_bytes: 60000000000,
              total_bytes: 460000000000,
              avail_bytes: 400000000000,
              used_fraction: 0.13,
            },
          ],
        }
      }
      if (path.startsWith("/plugins/proxmox/nodes/pve-01/rrd")) {
        return {
          timeframe: "hour",
          points: [{ time: 1732700000, cpu_ratio: 0.12, mem_used_bytes: 16000000000, mem_total_bytes: 32000000000, netin_bps: 1024, netout_bps: 512 }],
        }
      }
      if (path.startsWith("/plugins/proxmox/nodes/pve-01/qemu/102/rrd") || path.startsWith("/plugins/proxmox/nodes/pve-01/lxc/105/rrd")) {
        return {
          timeframe: "hour",
          points: [{ time: 1732700000, cpu_ratio: 0.05, mem_used_bytes: 1000000000, mem_total_bytes: 2000000000, netin_bps: 2048, netout_bps: 1024 }],
        }
      }
      if (path.startsWith("/plugins/proxmox/nodes/pve-01/tasks?")) {
        return {
          node: "pve-01",
          tasks: [
            { upid: "UPID:pve-01:001", type: "qmstart", status: "OK", state: "stopped", user: "auditor@pve", starttime: 1732700000, endtime: 1732700005, vmid: "102" },
          ],
        }
      }
      if (path === "/plugins/proxmox/nodes/pve-01/tasks/UPID%3Apve-01%3A001/log") {
        return { upid: "UPID:pve-01:001", state: "stopped", exitstatus: "OK", lines: [{ n: 1, t: "TASK OK" }] }
      }
      if (path.startsWith("/plugins/proxmox/nodes/pve-01/syslog")) {
        return { node: "pve-01", lines: [{ n: 1, t: "systemd[1]: Started PVE" }] }
      }
      if (path === "/plugins/proxmox/nodes/pve-01/qemu/102/actions/preview" && options?.method === "POST") {
        return {
          token: "example-token-placeholder",
          action_id: "shutdown",
          target: "qemu/102",
          risk: "reversible",
          summary: "Shutdown VM 102",
          warnings: [],
          expires_at: "2026-11-27T12:10:00Z",
        }
      }
      throw new Error(`Unexpected path: ${path}`)
    })
    resetTestSdk({ apiFetch })

    const Page = plugin.routes![0].element
    render(<Page pluginId="proxmox" />)

    await screen.findByText("cluster-01")
    const guestsTable = screen.getByTestId("proxmox-guests-table")
    expect(guestsTable).toHaveTextContent("cluster-01")
    expect(guestsTable).toHaveTextContent("64.0 GiB")
    expect(guestsTable).not.toHaveTextContent("0 B / 64.0 GiB")
    expect(guestsTable).not.toHaveTextContent("Force Stop")
    expect(screen.getByTestId("proxmox-storage-pools")).toHaveTextContent("fast-vm")

    fireEvent.click(screen.getByRole("button", { name: "Terminal" }))
    const guestSheet = await screen.findByTestId("proxmox-guest-sheet")
    expect(guestSheet).toHaveTextContent("ingress-proxy")
    expect(await screen.findByTestId("terminal-pane")).toHaveAttribute(
      "data-ws-url",
      "ws://127.0.0.1/api/v1/plugins/proxmox/ws/nodes/pve-01/lxc/105/terminal",
    )
    fireEvent.click(screen.getByRole("button", { name: "Close" }))
    expect(screen.queryByTestId("proxmox-guest-sheet")).toBeNull()

    const moreButtons = screen.getAllByRole("button", { name: "More actions" })
    fireEvent.click(moreButtons[0])
    expect(screen.getByRole("menuitem", { name: "Force Stop" })).toHaveAttribute("data-tone", "danger")
    fireEvent.click(screen.getByRole("menuitem", { name: "Shutdown" }))
    expect(await screen.findByRole("dialog")).toHaveTextContent("Shutdown VM 102")
    fireEvent.click(screen.getByText("Cancel"))

    fireEvent.click(screen.getByRole("tab", { name: "Tasks" }))
    fireEvent.click(await screen.findByText("qmstart"))
    expect(await screen.findByTestId("proxmox-task-log-panel")).toHaveTextContent("TASK OK")
    fireEvent.click(screen.getByRole("button", { name: "Close" }))

    fireEvent.click(screen.getByRole("tab", { name: "Syslog" }))
    expect(await screen.findByTestId("log-viewer")).toHaveTextContent("Started PVE")
  })

  it("isolates partial node endpoint errors and resets sheet on node switch", async () => {
    const apiFetch = vi.fn(async (path: string) => {
      if (path === "/plugins/proxmox/overview") {
        return {
          configured: true,
          read_only: true,
          console_web_url: "",
          nodes: [
            { node: "pve-01", status: "online", cpu_ratio: 0.1, max_cpu: 8, mem_used_bytes: 1000, mem_total_bytes: 2000, uptime_seconds: 100, pve_version: "9.1.1" },
            { node: "pve-02", status: "online", cpu_ratio: 0.2, max_cpu: 8, mem_used_bytes: 1000, mem_total_bytes: 2000, uptime_seconds: 200, pve_version: "9.1.1" },
          ],
          counts: { vms_running: 0, vms_total: 0, lxcs_running: 1, lxcs_total: 1 },
        }
      }
      if (path.endsWith("/guests")) {
        return {
          node: "pve-01",
          guests: [
            {
              vmid: 105,
              kind: "lxc",
              name: "edge-ct",
              status: "running",
              cpu_ratio: 0.02,
              cpus: 2,
              mem_used_bytes: 100,
              mem_total_bytes: 200,
              disk_used_bytes: 100,
              disk_total_bytes: 200,
              uptime_seconds: 100,
              tags: [],
              allowed_actions: [],
              terminal_available: true,
              console_url: "",
            },
          ],
        }
      }
      if (path.endsWith("/storage")) return { node: "pve-01", storages: [] }
      if (path.includes("/rrd")) return { timeframe: "hour", points: [] }
      if (path.includes("/tasks")) return { node: "pve-01", tasks: [] }
      if (path.includes("/syslog")) throw new Error("Syslog forbidden (403)")
      throw new Error(`Unexpected path: ${path}`)
    })
    resetTestSdk({ apiFetch })

    const Page = plugin.routes![0].element
    render(<Page pluginId="proxmox" />)

    await screen.findByText("edge-ct")
    expect(screen.getByTestId("proxmox-guests-table")).toHaveTextContent("edge-ct")
    fireEvent.click(screen.getByRole("button", { name: "Terminal" }))
    expect(await screen.findByTestId("terminal-pane")).toBeInTheDocument()

    fireEvent.click(screen.getByRole("button", { name: /pve-02/i }))
    expect(screen.queryByTestId("terminal-pane")).toBeNull()

    fireEvent.click(screen.getByRole("tab", { name: "Syslog" }))
    expect(await screen.findByTestId("log-viewer")).toHaveTextContent("Syslog forbidden (403)")
  })
})
