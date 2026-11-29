import { fireEvent, render, screen, within } from "@testing-library/react"
import { MemoryRouter } from "react-router-dom"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { formatRate, formatUptime } from "./format"
import plugin from "./index"
import { resetTestSdk } from "./test/setup"
import type { ProxmoxSnapshotItem } from "./types"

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

  it("renders guests with QEMU allocated disk, RowActions menu, unified Sheet, tasks Sheet, backups, disks, and syslog", async () => {
    const apiFetch = vi.fn(async (path: string, options?: { method?: string; body?: unknown }) => {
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
              ip_addresses: ["198.51.100.10"],
              primary_ip: "198.51.100.10",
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
              ip_addresses: ["203.0.113.15"],
              primary_ip: "203.0.113.15",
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
      if (path === "/plugins/proxmox/nodes/pve-01/lxc/105/snapshots" || path === "/plugins/proxmox/nodes/pve-01/qemu/102/snapshots") {
        return { node: "pve-01", kind: "qemu", vmid: 102, snapshots: [] }
      }
      if (path === "/plugins/proxmox/nodes/pve-01/qemu/102/agent-info") {
        return { node: "pve-01", vmid: 102, agent_running: false, ip_addresses: [], interfaces: [], filesystems: [] }
      }
      if (path.startsWith("/plugins/proxmox/nodes/pve-01/tasks?")) {
        return {
          node: "pve-01",
          tasks: [
            { upid: "UPID:pve-01:001", type: "qmstart", status: "OK", state: "stopped", user: "auditor@pve", starttime: 1732700000, endtime: 1732700005, vmid: "102" },
          ],
        }
      }
      if (path === "/plugins/proxmox/nodes/pve-01/backups") {
        return {
          node: "pve-01",
          stale_threshold_hours: 48,
          last_success_timestamp: 1732700120,
          age_hours: 2.5,
          stale: false,
          total_recent: 1,
          failed_recent: 0,
          jobs: [
            {
              upid: "UPID:pve-01:vzdump:001",
              vmid: "102",
              status: "OK",
              state: "stopped",
              starttime: 1732700000,
              endtime: 1732700120,
              duration_seconds: 120,
              size_bytes: 2 * 1024 ** 3,
              storage: "pbs-main",
              ok: true,
            },
          ],
        }
      }
      if (path === "/plugins/proxmox/nodes/pve-01/disks") {
        return {
          node: "pve-01",
          has_warnings: false,
          disks: [
            {
              devpath: "/dev/nvme0n1",
              model: "Enterprise NVMe",
              serial: "SN1234",
              size_bytes: 1024 ** 4,
              disk_type: "nvme",
              health: "PASSED",
              wearout: 98,
              temperature_c: 36,
              used: "ZFS",
            },
          ],
          zfs_pools: [
            {
              name: "rpool",
              health: "ONLINE",
              size_bytes: 1024 ** 4,
              alloc_bytes: 256 * 1024 ** 3,
              free_bytes: 768 * 1024 ** 3,
              frag_percent: 8,
              degraded: false,
            },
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
    expect(guestsTable).toHaveTextContent("198.51.100.10")
    expect(guestsTable).toHaveTextContent("203.0.113.15")
    expect(guestsTable).toHaveTextContent("64.0 GiB")
    expect(guestsTable).not.toHaveTextContent("0 B / 64.0 GiB")
    expect(guestsTable).not.toHaveTextContent("Force Stop")
    expect(screen.getByTestId("proxmox-storage-pools")).toHaveTextContent("fast-vm")

    fireEvent.click(screen.getByRole("button", { name: "Terminal" }))
    const guestSheet = await screen.findByTestId("proxmox-guest-sheet")
    expect(guestSheet).toHaveTextContent("ingress-proxy")
    expect(guestSheet).toHaveTextContent("Press Enter if terminal prompt is blank")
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
    const taskLogPanel = await screen.findByTestId("proxmox-task-log-panel")
    expect(taskLogPanel).toHaveTextContent("TASK OK")
    expect(within(taskLogPanel).queryByRole("button", { name: /Pause/i })).toBeNull()
    expect(within(taskLogPanel).queryByRole("button", { name: /Timestamps/i })).toBeNull()
    fireEvent.click(screen.getByRole("button", { name: "Close" }))

    fireEvent.click(screen.getByRole("tab", { name: "Backups" }))
    const backupsPanel = await screen.findByTestId("proxmox-backups-panel")
    expect(backupsPanel).toHaveTextContent("Backups Healthy")
    expect(backupsPanel).toHaveTextContent("pbs-main")
    expect(backupsPanel).not.toHaveTextContent("2.5h ago")

    fireEvent.click(screen.getByRole("tab", { name: "Disks & ZFS" }))
    const disksPanel = await screen.findByTestId("proxmox-disks-panel")
    expect(disksPanel).toHaveTextContent("Enterprise NVMe")
    expect(disksPanel).toHaveTextContent("PASSED")
    expect(disksPanel).toHaveTextContent("98%")
    expect(disksPanel).toHaveTextContent("36 °C")
    expect(disksPanel).toHaveTextContent("rpool")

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
      if (path.endsWith("/backups")) {
        return {
          node: "pve-01",
          stale_threshold_hours: 48,
          last_success_timestamp: null,
          age_hours: null,
          stale: false,
          total_recent: 0,
          failed_recent: 0,
          jobs: [],
        }
      }
      if (path.endsWith("/disks")) return { node: "pve-01", disks: [], zfs_pools: [], has_warnings: false }
      if (path.endsWith("/snapshots")) return { node: "pve-01", kind: "lxc", vmid: 105, snapshots: [] }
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

  it("displays QEMU guest agent IPs/filesystems and supports snapshot create/rollback/delete via ConfirmActionDialog", async () => {
    const snapshotsState: ProxmoxSnapshotItem[] = [
      {
        name: "baseline",
        description: "Initial install",
        snaptime: 1732700000,
        vmstate: true,
        parent: null,
        is_current: false,
      },
    ]
    const previewCalls: Array<Record<string, unknown>> = []
    const executeCalls: Array<Record<string, unknown>> = []

    const apiFetch = vi.fn(async (path: string, options?: { method?: string; body?: unknown }) => {
      if (path === "/plugins/proxmox/overview") {
        return {
          configured: true,
          read_only: false,
          console_web_url: "https://pve.example.com:8006",
          nodes: [
            { node: "pve-01", status: "online", cpu_ratio: 0.1, max_cpu: 8, mem_used_bytes: 1000, mem_total_bytes: 2000, uptime_seconds: 100, pve_version: "9.1.1" },
          ],
          counts: { vms_running: 1, vms_total: 1, lxcs_running: 0, lxcs_total: 0 },
        }
      }
      if (path === "/plugins/proxmox/nodes/pve-01/guests") {
        return {
          node: "pve-01",
          guests: [
            {
              vmid: 102,
              kind: "qemu",
              name: "app-vm",
              status: "running",
              cpu_ratio: 0.1,
              cpus: 4,
              mem_used_bytes: 4 * 1024 ** 3,
              mem_total_bytes: 8 * 1024 ** 3,
              disk_used_bytes: 0,
              disk_total_bytes: 100 * 1024 ** 3,
              uptime_seconds: 3600,
              tags: [],
              allowed_actions: ["shutdown", "reboot", "stop"],
              terminal_available: false,
              console_url: "",
            },
          ],
        }
      }
      if (path === "/plugins/proxmox/nodes/pve-01/storage") return { node: "pve-01", storages: [] }
      if (path.includes("/rrd")) return { timeframe: "hour", points: [] }
      if (path.includes("/tasks")) return { node: "pve-01", tasks: [] }
      if (path.endsWith("/backups")) {
        return { node: "pve-01", stale_threshold_hours: 48, last_success_timestamp: null, age_hours: null, stale: false, total_recent: 0, failed_recent: 0, jobs: [] }
      }
      if (path.endsWith("/disks")) return { node: "pve-01", disks: [], zfs_pools: [], has_warnings: false }
      if (path.includes("/syslog")) return { node: "pve-01", lines: [] }
      if (path === "/plugins/proxmox/nodes/pve-01/qemu/102/agent-info") {
        return {
          node: "pve-01",
          vmid: 102,
          agent_running: true,
          ip_addresses: ["198.51.100.10"],
          interfaces: [{ name: "eth0", mac_address: "bc:24:11:00:00:10", ip_addresses: ["198.51.100.10"] }],
          filesystems: [
            { name: "vda1", mountpoint: "/", fs_type: "ext4", used_bytes: 40 * 1024 ** 3, total_bytes: 100 * 1024 ** 3, used_fraction: 0.4 },
          ],
        }
      }
      if (path === "/plugins/proxmox/nodes/pve-01/qemu/102/snapshots") {
        return { node: "pve-01", kind: "qemu", vmid: 102, snapshots: [...snapshotsState] }
      }
      if (path === "/plugins/proxmox/nodes/pve-01/qemu/102/actions/preview" && options?.method === "POST") {
        const body = (options.body as Record<string, unknown> | undefined) ?? {}
        previewCalls.push(body)
        const action = String(body.action ?? "")
        return {
          token: `example-token-${action}`,
          action_id: action,
          target: "pve-01/qemu/102",
          risk: action === "create_snapshot" ? "reversible" : "sensitive",
          summary: `${action} ${String(body.snapname ?? "")}`,
          warnings: action === "create_snapshot" ? [] : [`Warning for ${action}`],
          expires_at: "2026-11-28T18:00:00Z",
        }
      }
      if (path === "/plugins/proxmox/nodes/pve-01/qemu/102/actions/execute" && options?.method === "POST") {
        const body = (options.body as Record<string, unknown> | undefined) ?? {}
        executeCalls.push(body)
        const token = String(body.token ?? "")
        if (token.includes("create_snapshot")) {
          snapshotsState.unshift({
            name: "pre-upgrade",
            description: "Before upgrade",
            snaptime: 1732700500,
            vmstate: true,
            parent: "baseline",
            is_current: false,
          })
        } else if (token.includes("delete_snapshot")) {
          const idx = snapshotsState.findIndex((s) => s.name === "pre-upgrade")
          if (idx >= 0) snapshotsState.splice(idx, 1)
        }
        return {
          audit_id: "aud-1",
          action_id: token.replace("example-token-", ""),
          target: "pve-01/qemu/102",
          status: "succeeded",
          message: "Snapshot action succeeded",
          details: { upid: "UPID:pve-01:snap" },
        }
      }
      throw new Error(`Unexpected path: ${path}`)
    })
    resetTestSdk({ apiFetch })

    const Page = plugin.routes![0].element
    render(<Page pluginId="proxmox" />)

    fireEvent.click(await screen.findByText("app-vm"))
    const agentPanel = await screen.findByTestId("proxmox-guest-agent-panel")
    expect(agentPanel).toHaveTextContent("198.51.100.10")
    expect(agentPanel).toHaveTextContent("ext4")
    expect(agentPanel).toHaveTextContent("40.0 GiB / 100.0 GiB")

    fireEvent.click(screen.getByRole("tab", { name: "Snapshots" }))
    const snapshotsList = await screen.findByTestId("proxmox-snapshots-list")
    expect(snapshotsList).toHaveTextContent("baseline")

    fireEvent.change(screen.getByLabelText("Snapshot Name"), { target: { value: "pre-upgrade" } })
    fireEvent.change(screen.getByLabelText("Description"), { target: { value: "Before upgrade" } })
    fireEvent.click(screen.getByLabelText("Include RAM state (vmstate)"))
    fireEvent.click(screen.getByRole("button", { name: "Create Snapshot" }))

    expect(await screen.findByRole("button", { name: "Execute" })).toBeInTheDocument()
    const createHeading = await screen.findByText(/Confirm Guest Action/)
    expect(createHeading.closest('[role="dialog"]')).toHaveTextContent("pre-upgrade")
    fireEvent.click(screen.getByRole("button", { name: "Execute" }))

    expect(await screen.findByTestId("proxmox-snapshots-list")).toHaveTextContent("pre-upgrade")
    expect(previewCalls[0]).toEqual({
      action: "create_snapshot",
      snapname: "pre-upgrade",
      description: "Before upgrade",
      include_ram: true,
    })

    const rollbackButtons = screen.getAllByRole("button", { name: "Rollback" })
    fireEvent.click(rollbackButtons[1])
    expect(await screen.findByRole("button", { name: "Execute" })).toBeInTheDocument()
    const rbHeading = await screen.findByText(/Confirm Guest Action/)
    expect(rbHeading.closest('[role="dialog"]')).toHaveTextContent("Warning for rollback_snapshot")
    fireEvent.click(screen.getByRole("button", { name: "Execute" }))

    await screen.findByText(/Snapshot action succeeded/)
    const deleteButtons = screen.getAllByRole("button", { name: "Delete" })
    fireEvent.click(deleteButtons[0])
    expect(await screen.findByRole("button", { name: "Execute" })).toBeInTheDocument()
    const delHeading = await screen.findByText(/Confirm Guest Action/)
    expect(delHeading.closest('[role="dialog"]')).toHaveTextContent("Warning for delete_snapshot")
    fireEvent.click(screen.getByRole("button", { name: "Execute" }))

    await screen.findByTestId("proxmox-snapshots-list")
    expect(previewCalls.map((c) => c.action)).toEqual([
      "create_snapshot",
      "rollback_snapshot",
      "delete_snapshot",
    ])
    expect(executeCalls).toHaveLength(3)
  })

  it("renders Chinese locale, stale backup warning, hardware disk warnings, and unavailable guest agent fallback", async () => {
    const apiFetch = vi.fn(async (path: string) => {
      if (path === "/plugins/proxmox/overview") {
        return {
          configured: true,
          read_only: true,
          console_web_url: "",
          nodes: [
            { node: "pve-01", status: "online", cpu_ratio: 0.1, max_cpu: 8, mem_used_bytes: 1000, mem_total_bytes: 2000, uptime_seconds: 100, pve_version: "9.1.1" },
          ],
          counts: { vms_running: 1, vms_total: 1, lxcs_running: 0, lxcs_total: 0 },
        }
      }
      if (path === "/plugins/proxmox/nodes/pve-01/guests") {
        return {
          node: "pve-01",
          guests: [
            {
              vmid: 102,
              kind: "qemu",
              name: "db-vm",
              status: "running",
              cpu_ratio: 0.2,
              cpus: 4,
              mem_used_bytes: 1024,
              mem_total_bytes: 2048,
              disk_used_bytes: 0,
              disk_total_bytes: 40 * 1024 ** 3,
              uptime_seconds: 120,
              tags: [],
              allowed_actions: [],
              terminal_available: false,
              console_url: "",
            },
          ],
        }
      }
      if (path === "/plugins/proxmox/nodes/pve-01/storage") return { node: "pve-01", storages: [] }
      if (path.includes("/rrd")) return { timeframe: "hour", points: [] }
      if (path.includes("/tasks")) return { node: "pve-01", tasks: [] }
      if (path.includes("/syslog")) return { node: "pve-01", lines: [] }
      if (path === "/plugins/proxmox/nodes/pve-01/backups") {
        return {
          node: "pve-01",
          stale_threshold_hours: 48,
          last_success_timestamp: null,
          age_hours: null,
          stale: true,
          total_recent: 1,
          failed_recent: 1,
          jobs: [
            {
              upid: "UPID:pve-01:vzdump:fail",
              vmid: "102",
              status: "ERROR",
              state: "stopped",
              starttime: 1732700000,
              endtime: 1732700020,
              duration_seconds: 20,
              size_bytes: null,
              storage: "local",
              ok: false,
            },
          ],
        }
      }
      if (path === "/plugins/proxmox/nodes/pve-01/disks") {
        return {
          node: "pve-01",
          has_warnings: true,
          disks: [
            {
              devpath: "/dev/sda",
              model: "SATA SSD",
              serial: "SN99",
              size_bytes: 500 * 1024 ** 3,
              disk_type: "sata",
              health: "FAILED",
              wearout: 5,
              temperature_c: 68,
              used: "ZFS",
            },
          ],
          zfs_pools: [
            {
              name: "tank",
              health: "DEGRADED",
              size_bytes: 1000,
              alloc_bytes: 600,
              free_bytes: 400,
              frag_percent: 25,
              degraded: true,
            },
          ],
        }
      }
      if (path === "/plugins/proxmox/nodes/pve-01/qemu/102/agent-info") {
        return { node: "pve-01", vmid: 102, agent_running: false, ip_addresses: [], interfaces: [], filesystems: [] }
      }
      if (path === "/plugins/proxmox/nodes/pve-01/qemu/102/snapshots") {
        return { node: "pve-01", kind: "qemu", vmid: 102, snapshots: [] }
      }
      throw new Error(`Unexpected path: ${path}`)
    })
    resetTestSdk({ locale: "zh", apiFetch })

    const Page = plugin.routes![0].element
    render(<Page pluginId="proxmox" />)

    await screen.findByText("db-vm")

    fireEvent.click(screen.getByRole("tab", { name: "备份" }))
    const backupsPanel = await screen.findByTestId("proxmox-backups-panel")
    expect(backupsPanel).toHaveTextContent("备份已过期")
    expect(backupsPanel).toHaveTextContent("暂无成功备份")

    fireEvent.click(screen.getByRole("tab", { name: "磁盘与 ZFS" }))
    const disksPanel = await screen.findByTestId("proxmox-disks-panel")
    expect(disksPanel).toHaveTextContent("硬件告警")
    expect(disksPanel).toHaveTextContent("DEGRADED")

    fireEvent.click(screen.getByRole("tab", { name: "实例" }))
    fireEvent.click(await screen.findByText("db-vm"))
    const agentPanel = await screen.findByTestId("proxmox-guest-agent-panel")
    expect(agentPanel).toHaveTextContent("Guest Agent 未运行")

    fireEvent.click(screen.getByRole("tab", { name: "快照管理" }))
    expect(await screen.findByTestId("proxmox-guest-snapshots-panel")).toHaveTextContent("已禁用快照变更")
  })

  it("refetches only the targeted RRD endpoint when toggling timeframe and passes bounded Memory Sparkline scale", async () => {
    const apiFetch = vi.fn(async (path: string) => {
      if (path === "/plugins/proxmox/overview") {
        return {
          configured: true,
          read_only: true,
          console_web_url: "",
          nodes: [
            { node: "pve-01", status: "online", cpu_ratio: 0.25, max_cpu: 8, mem_used_bytes: 4 * 1024 ** 3, mem_total_bytes: 16 * 1024 ** 3, uptime_seconds: 86400, pve_version: "9.1.1" },
          ],
          counts: { vms_running: 1, vms_total: 1, lxcs_running: 0, lxcs_total: 0 },
        }
      }
      if (path === "/plugins/proxmox/nodes/pve-01/guests") {
        return {
          node: "pve-01",
          guests: [
            {
              vmid: 102,
              kind: "qemu",
              name: "app-vm",
              status: "running",
              cpu_ratio: 0.15,
              cpus: 4,
              mem_used_bytes: 4 * 1024 ** 3,
              mem_total_bytes: 16 * 1024 ** 3,
              disk_used_bytes: 0,
              disk_total_bytes: 80 * 1024 ** 3,
              uptime_seconds: 7200,
              tags: [],
              allowed_actions: [],
              terminal_available: false,
              console_url: "",
              ip_addresses: ["198.51.100.10"],
              primary_ip: "198.51.100.10",
            },
          ],
        }
      }
      if (path === "/plugins/proxmox/nodes/pve-01/storage") return { node: "pve-01", storages: [] }
      if (path.startsWith("/plugins/proxmox/nodes/pve-01/rrd")) {
        return {
          timeframe: "day",
          points: [
            { time: 1732700000, cpu_ratio: 0.1, mem_used_bytes: 3 * 1024 ** 3, mem_total_bytes: 16 * 1024 ** 3, netin_bps: 1024, netout_bps: 512 },
            { time: 1732700600, cpu_ratio: 0.25, mem_used_bytes: 4 * 1024 ** 3, mem_total_bytes: 16 * 1024 ** 3, netin_bps: 2048, netout_bps: 1024 },
          ],
        }
      }
      if (path.startsWith("/plugins/proxmox/nodes/pve-01/qemu/102/rrd")) {
        return {
          timeframe: "week",
          points: [
            { time: 1732700000, cpu_ratio: 0.12, mem_used_bytes: 4 * 1024 ** 3, mem_total_bytes: 16 * 1024 ** 3, netin_bps: 2048, netout_bps: 1024 },
          ],
        }
      }
      if (path === "/plugins/proxmox/nodes/pve-01/qemu/102/snapshots") {
        return { node: "pve-01", kind: "qemu", vmid: 102, snapshots: [] }
      }
      if (path === "/plugins/proxmox/nodes/pve-01/qemu/102/agent-info") {
        return { node: "pve-01", vmid: 102, agent_running: false, available: false, reason: "agent_unavailable", ip_addresses: [], interfaces: [], filesystems: [] }
      }
      if (path.includes("/tasks")) return { node: "pve-01", tasks: [] }
      if (path.endsWith("/backups")) return { node: "pve-01", stale_threshold_hours: 48, last_success_timestamp: null, age_hours: null, stale: false, total_recent: 0, failed_recent: 0, jobs: [] }
      if (path.endsWith("/disks")) return { node: "pve-01", disks: [], zfs_pools: [], has_warnings: false }
      if (path.includes("/syslog")) return { node: "pve-01", lines: [] }
      throw new Error(`Unexpected path: ${path}`)
    })
    resetTestSdk({ apiFetch })

    const Page = plugin.routes![0].element
    render(<Page pluginId="proxmox" />)

    await screen.findByText("app-vm")
    const memSparkline = screen.getByRole("img", { name: "Memory" })
    expect(memSparkline).toHaveAttribute("data-min", "0")
    expect(memSparkline).toHaveAttribute("data-max", String(16 * 1024 ** 3))

    apiFetch.mockClear()
    fireEvent.click(screen.getByRole("button", { name: "24h" }))
    await screen.findByText("app-vm")
    expect(apiFetch.mock.calls.map((c) => c[0])).toEqual(["/plugins/proxmox/nodes/pve-01/rrd?timeframe=day"])

    fireEvent.click(screen.getByText("app-vm"))
    const sheet = await screen.findByTestId("proxmox-guest-sheet")
    const rrdPanel = within(sheet).getByTestId("proxmox-guest-rrd-panel")
    const rrdGrid = rrdPanel.querySelector('[data-columns="2"]')
    expect(rrdGrid).not.toBeNull()
    expect(rrdGrid).toHaveClass("grid-cols-1", "sm:grid-cols-2")
    expect(rrdGrid).not.toHaveClass("xl:grid-cols-4")

    apiFetch.mockClear()
    fireEvent.click(within(sheet).getByRole("button", { name: "7d" }))
    await screen.findByTestId("proxmox-guest-sheet")
    expect(apiFetch.mock.calls.map((c) => c[0])).toEqual([
      "/plugins/proxmox/nodes/pve-01/qemu/102/rrd?timeframe=week",
    ])
  })

  it("handles QGA permission_denied, hides empty Backup columns and empty ZFS, localizes ZH task/disk details, and formats binary rates & ZH uptime", async () => {
    expect(formatUptime(76 * 86400 + 18 * 3600, "zh")).toBe("76 天 18 小时")
    expect(formatRate(2048)).toBe("2.00 KiB/s")

    const apiFetch = vi.fn(async (path: string) => {
      if (path === "/plugins/proxmox/overview") {
        return {
          configured: true,
          read_only: true,
          console_web_url: "",
          nodes: [
            { node: "pve-01", status: "online", cpu_ratio: 0.1, max_cpu: 8, mem_used_bytes: 1000, mem_total_bytes: 2000, uptime_seconds: 76 * 86400 + 18 * 3600, pve_version: "9.1.1" },
          ],
          counts: { vms_running: 1, vms_total: 1, lxcs_running: 0, lxcs_total: 0 },
        }
      }
      if (path === "/plugins/proxmox/nodes/pve-01/guests") {
        return {
          node: "pve-01",
          guests: [
            {
              vmid: 102,
              kind: "qemu",
              name: "db-vm",
              status: "running",
              cpu_ratio: 0.1,
              cpus: 4,
              mem_used_bytes: 1024,
              mem_total_bytes: 2048,
              disk_used_bytes: 0,
              disk_total_bytes: 40 * 1024 ** 3,
              uptime_seconds: 76 * 86400 + 18 * 3600,
              tags: [],
              allowed_actions: [],
              terminal_available: false,
              console_url: "",
              ip_addresses: ["198.51.100.10"],
              primary_ip: "198.51.100.10",
            },
          ],
        }
      }
      if (path === "/plugins/proxmox/nodes/pve-01/storage") return { node: "pve-01", storages: [] }
      if (path.includes("/rrd")) return { timeframe: "hour", points: [] }
      if (path.includes("/syslog")) return { node: "pve-01", lines: [] }
      if (path.startsWith("/plugins/proxmox/nodes/pve-01/tasks?")) {
        return {
          node: "pve-01",
          tasks: [
            {
              upid: "UPID:pve-01:ok1",
              type: "qmstart",
              status: "OK",
              state: "stopped",
              user: "auditor@pve",
              starttime: 1732700100,
              endtime: 1732700105,
              vmid: "102",
            },
            {
              upid: "UPID:pve-01:fail1",
              type: "vzdump",
              status: "ERROR: backup of VM 102 failed with very long diagnostic string",
              state: "stopped",
              user: "auditor@pve",
              starttime: 1732700000,
              endtime: 1732700010,
              vmid: "102",
            },
          ],
        }
      }
      if (path === "/plugins/proxmox/nodes/pve-01/tasks/UPID%3Apve-01%3Aok1/log") {
        return {
          upid: "UPID:pve-01:ok1",
          state: "stopped",
          exitstatus: "OK",
          lines: [{ n: 1, t: "TASK OK" }],
        }
      }
      if (path === "/plugins/proxmox/nodes/pve-01/tasks/UPID%3Apve-01%3Afail1/log") {
        return {
          upid: "UPID:pve-01:fail1",
          state: "stopped",
          exitstatus: "ERROR: backup of VM 102 failed with very long diagnostic string",
          lines: [{ n: 1, t: "ERROR: backup failed" }],
        }
      }
      if (path === "/plugins/proxmox/nodes/pve-01/backups") {
        return {
          node: "pve-01",
          stale_threshold_hours: 48,
          last_success_timestamp: null,
          age_hours: null,
          stale: true,
          total_recent: 1,
          failed_recent: 0,
          jobs: [
            {
              upid: "UPID:pve-01:vzdump:multi",
              vmid: null,
              guest_name: null,
              status: "OK",
              state: "stopped",
              starttime: 1732700000,
              endtime: 1732700120,
              duration_seconds: 120,
              size_bytes: null,
              storage: null,
              ok: true,
            },
          ],
        }
      }
      if (path === "/plugins/proxmox/nodes/pve-01/disks") {
        return {
          node: "pve-01",
          has_warnings: true,
          disks: [
            {
              devpath: "/dev/nvme0n1",
              model: "NVMe A",
              serial: "SN1",
              size_bytes: 1000,
              disk_type: "nvme",
              health: "PASSED",
              wearout: 30,
              temperature_c: 38,
              used: "BIOS boot",
            },
            {
              devpath: "/dev/sda",
              model: "SATA B",
              serial: "SN2",
              size_bytes: 2000,
              disk_type: "sata",
              health: "OK",
              wearout: 10,
              temperature_c: 40,
              used: "linux_raid_member",
            },
            {
              devpath: "/dev/sdb",
              model: "SATA C",
              serial: "SN3",
              size_bytes: 2000,
              disk_type: "sata",
              health: "OK",
              wearout: 95,
              temperature_c: 34,
              used: "LVM",
            },
          ],
          zfs_pools: [],
        }
      }
      if (path === "/plugins/proxmox/nodes/pve-01/qemu/102/agent-info") {
        return {
          node: "pve-01",
          vmid: 102,
          agent_running: false,
          available: false,
          reason: "permission_denied",
          ip_addresses: [],
          interfaces: [],
          filesystems: [],
        }
      }
      if (path === "/plugins/proxmox/nodes/pve-01/qemu/102/snapshots") {
        return { node: "pve-01", kind: "qemu", vmid: 102, snapshots: [] }
      }
      throw new Error(`Unexpected path: ${path}`)
    })
    resetTestSdk({ locale: "zh", apiFetch })

    const Page = plugin.routes![0].element
    render(<Page pluginId="proxmox" />)

    await screen.findByText("db-vm")
    expect(screen.getByTestId("page-header-meta")).toHaveTextContent("76 天 18 小时")

    fireEvent.click(screen.getByRole("tab", { name: "任务" }))
    fireEvent.click(await screen.findByText("启动虚拟机 (qmstart)"))
    const okTaskPanel = await screen.findByTestId("proxmox-task-log-panel")
    expect(okTaskPanel).toHaveTextContent("已停止 · 正常")
    fireEvent.click(screen.getByRole("button", { name: "Close" }))

    fireEvent.click(await screen.findByText("备份 (vzdump)"))
    const taskPanel = await screen.findByTestId("proxmox-task-log-panel")
    expect(taskPanel).toHaveTextContent("ERROR: backup of VM 102 failed with very long diagnostic string")
    fireEvent.click(screen.getByRole("button", { name: "Close" }))

    fireEvent.click(screen.getByRole("tab", { name: "备份" }))
    const backupsPanel = await screen.findByTestId("proxmox-backups-panel")
    expect(backupsPanel).toHaveTextContent("多实例")
    expect(backupsPanel.querySelector('[data-col-id="storage"]')).toBeNull()
    expect(backupsPanel.querySelector('[data-col-id="size"]')).toBeNull()

    fireEvent.click(screen.getByRole("tab", { name: "磁盘与 ZFS" }))
    const disksPanel = await screen.findByTestId("proxmox-disks-panel")
    expect(disksPanel).toHaveTextContent("通过")
    expect(disksPanel).toHaveTextContent("38 °C")
    expect(disksPanel).toHaveTextContent("BIOS 引导")
    expect(disksPanel).toHaveTextContent("Linux RAID 成员")
    expect(disksPanel).toHaveTextContent("LVM 卷")
    expect(disksPanel.querySelector('[class*="text-warning-ink"]')).not.toBeNull()
    expect(disksPanel.querySelector('[class*="text-danger-ink"]')).not.toBeNull()
    expect(screen.queryByTestId("proxmox-zfs-pools")).toBeNull()

    fireEvent.click(screen.getByRole("tab", { name: "实例" }))
    fireEvent.click(await screen.findByText("db-vm"))
    const agentPanel = await screen.findByTestId("proxmox-guest-agent-panel")
    expect(agentPanel).toHaveTextContent("缺少 Guest Agent 访问权限")
    expect(within(agentPanel).queryByRole("alert")).toBeNull()
  })

  it("deep-links to node, guest sheet, and sheet tab via URL query params", async () => {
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
          counts: { vms_running: 1, vms_total: 1, lxcs_running: 0, lxcs_total: 0 },
        }
      }
      if (path === "/plugins/proxmox/nodes/pve-02/guests") {
        return {
          node: "pve-02",
          guests: [
            {
              vmid: 105,
              kind: "qemu",
              name: "deep-vm",
              status: "running",
              cpu_ratio: 0.1,
              cpus: 4,
              mem_used_bytes: 1024,
              mem_total_bytes: 2048,
              disk_used_bytes: 0,
              disk_total_bytes: 20 * 1024 ** 3,
              uptime_seconds: 100,
              tags: [],
              allowed_actions: [],
              terminal_available: false,
              console_url: "",
            },
          ],
        }
      }
      if (path.includes("/snapshots")) {
        return {
          node: "pve-02",
          kind: "qemu",
          vmid: 105,
          snapshots: [{ name: "deep-snap", description: "Linked", snaptime: 1732700000, vmstate: false, parent: null, is_current: false }],
        }
      }
      if (path.includes("/storage")) return { node: "pve-02", storages: [] }
      if (path.includes("/rrd")) return { timeframe: "hour", points: [] }
      if (path.includes("/tasks")) return { node: "pve-02", tasks: [] }
      if (path.includes("/backups")) return { node: "pve-02", stale_threshold_hours: 48, last_success_timestamp: null, age_hours: null, stale: false, total_recent: 0, failed_recent: 0, jobs: [] }
      if (path.includes("/disks")) return { node: "pve-02", disks: [], zfs_pools: [], has_warnings: false }
      if (path.includes("/syslog")) return { node: "pve-02", lines: [] }
      if (path.includes("/agent-info")) return { node: "pve-02", vmid: 105, agent_running: false, available: false, reason: "agent_unavailable", ip_addresses: [], interfaces: [], filesystems: [] }
      throw new Error(`Unexpected path: ${path}`)
    })
    resetTestSdk({ apiFetch })

    const Page = plugin.routes![0].element
    render(
      <MemoryRouter initialEntries={["/p/proxmox?node=pve-02&vmid=105&tab=snapshots"]}>
        <Page pluginId="proxmox" />
      </MemoryRouter>,
    )

    const sheet = await screen.findByTestId("proxmox-guest-sheet")
    expect(sheet).toHaveTextContent("deep-vm")
    expect(await within(sheet).findByTestId("proxmox-snapshots-list")).toHaveTextContent("deep-snap")
  })
})
