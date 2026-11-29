import { fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { countCsvRecords, resolveAuditResourceLink } from "./helpers"
import { formatAuditSummary, localizeActionLabel, localizePluginName } from "./i18n"
import plugin from "./index"
import { resetTestSdk } from "./test/setup"

describe("ops_audit plugin UI", () => {
  beforeEach(() => {
    resetTestSdk()
  })

  afterEach(() => {
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  it("exports valid v1 plugin descriptor with meta", () => {
    expect(plugin.apiVersion).toBe("v1")
    expect(plugin.id).toBe("ops_audit")
    expect(plugin.meta?.name).toBe("Audit")
    expect(plugin.meta?.nameZh).toBe("审计")
    expect(plugin.routes).toHaveLength(1)
    expect(plugin.routes?.[0].path).toBe("")
  })

  it("renders a single unified search box, separate Action/Summary columns, fallback plugin options, and Sheet detail", async () => {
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
    expect(headerMeta).toHaveTextContent("5 total")

    // Only one search input (DataTable's duplicate built-in searchable input must be disabled).
    const toolbar = screen.getByTestId("audit-entries-table-toolbar")
    expect(toolbar.querySelectorAll('input[type="search"]')).toHaveLength(0)
    expect(screen.getAllByPlaceholderText("Search target, action, summary...")).toHaveLength(1)

    // Fallback dropdown still exposes installed official plugins & runbooks when /api/v1/plugins fails.
    const pluginSelect = screen.getByLabelText("Plugin") as HTMLSelectElement
    const optionValues = Array.from(pluginSelect.options).map((opt) => opt.value)
    expect(optionValues).toEqual(
      expect.arrayContaining([
        "edge_health",
        "storage_backup",
        "docker_compose",
        "dns_cache_ops",
        "endpoint_triage",
        "backup_verify",
      ]),
    )

    // Separate Action and Summary column headers.
    const table = screen.getByTestId("audit-entries-table")
    const headers = within(table).getAllByRole("columnheader").map((th) => th.textContent)
    expect(headers).toContain("Action")
    expect(headers).toContain("Summary")
    expect(table).toHaveTextContent("Rollout Restart")
    expect(table).toHaveTextContent("rollout_restart")
    expect(table).toHaveTextContent("Restarted deployment default/web")
    expect(table).toHaveTextContent("deployment/default/web")

    expect(screen.queryByRole("button", { name: "Apply" })).toBeNull()
    expect(screen.queryByRole("button", { name: "Reset" })).toBeNull()

    fireEvent.change(pluginSelect, { target: { value: "kubernetes" } })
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
    expect(screen.queryByTestId("audit-session-metrics")).toBeNull()
  })

  it("supports keyword search, time range filter, webhook indicator, export confirmation banners, and terminal session metrics", async () => {
    const apiFetch = vi.fn(async (path: string) => {
      if (path === "/plugins/ops_audit/summary") {
        return {
          persistent: true,
          total_entries: 1,
          last_24h: { total: 1, succeeded: 1, failed: 0, blocked: 0 },
          webhook_enabled: true,
        }
      }
      if (path.startsWith("/plugins/ops_audit/entries?")) {
        return {
          total: 1,
          entries: [
            {
              id: "aud-term-1",
              occurred_at: "2026-11-28T10:00:00Z",
              actor: "sre-alice",
              plugin_id: "proxmox",
              action_id: "lxc.terminal",
              target: "pve-01/lxc/106",
              risk: "sensitive",
              status: "succeeded",
              summary: "Closed LXC terminal session on pve-01/lxc/106 (125s)",
              metadata: {
                raw_outcome: "closed",
                duration_seconds: 125,
                bytes_in: 512,
                bytes_out: 4096,
              },
            },
          ],
        }
      }
      if (path === "/plugins/ops_audit/entries/aud-term-1") {
        return {
          id: "aud-term-1",
          occurred_at: "2026-11-28T10:00:00Z",
          actor: "sre-alice",
          plugin_id: "proxmox",
          action_id: "lxc.terminal",
          target: "pve-01/lxc/106",
          risk: "sensitive",
          status: "succeeded",
          summary: "Closed LXC terminal session on pve-01/lxc/106 (125s)",
          metadata: {
            raw_outcome: "closed",
            duration_seconds: 125,
            bytes_in: 512,
            bytes_out: 4096,
          },
        }
      }
      throw new Error(`Unexpected path: ${path}`)
    })
    resetTestSdk({ apiFetch })

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url.includes("format=csv")) {
        return new Response("id,occurred_at\naud-term-1,2026-11-28T10:00:00Z\n", { status: 200 })
      }
      return new Response(
        '{"id":"aud-term-1"}\n{"id":"aud-term-2"}\n',
        { status: 200 },
      )
    })
    vi.stubGlobal("fetch", fetchMock)
    const createObjectUrlSpy = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:ops-audit-export")
    const revokeObjectUrlSpy = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => undefined)
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined)

    const Page = plugin.routes![0].element
    render(<Page pluginId="ops_audit" />)

    expect(await screen.findByTestId("audit-webhook-indicator")).toHaveTextContent("Webhook active")

    fireEvent.change(screen.getByLabelText("Search logs"), { target: { value: "lxc/106" } })
    await waitFor(() => {
      expect(apiFetch.mock.calls.some(([p]) => String(p).includes("q=lxc%2F106"))).toBe(true)
    })

    fireEvent.click(screen.getByRole("button", { name: "24h" }))
    await waitFor(() => {
      expect(apiFetch.mock.calls.some(([p]) => String(p).includes("since="))).toBe(true)
    })

    fireEvent.click(screen.getByRole("button", { name: "Export CSV" }))
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledTimes(1)
    })
    const csvCallUrl = String(fetchMock.mock.calls[0][0])
    expect(csvCallUrl).toContain("/api/v1/plugins/ops_audit/entries/export?")
    expect(csvCallUrl).toContain("format=csv")
    expect(csvCallUrl).toContain("q=lxc%2F106")
    expect(csvCallUrl).toContain("since=")
    expect(clickSpy).toHaveBeenCalledTimes(1)
    expect(createObjectUrlSpy).toHaveBeenCalledTimes(1)
    expect(revokeObjectUrlSpy).toHaveBeenCalledWith("blob:ops-audit-export")
    expect(await screen.findByTestId("audit-export-feedback")).toHaveTextContent(
      "Exported CSV (1 entry, filtered)",
    )

    fireEvent.click(screen.getByRole("button", { name: "Export JSONL" }))
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledTimes(2)
    })
    expect(String(fetchMock.mock.calls[1][0])).toContain("format=jsonl")
    expect(await screen.findByTestId("audit-export-feedback")).toHaveTextContent(
      "Exported JSONL (2 entries, filtered)",
    )

    fireEvent.click(screen.getByRole("button", { name: "Dismiss" }))
    expect(screen.queryByTestId("audit-export-feedback")).toBeNull()

    fireEvent.click(screen.getByText("pve-01/lxc/106"))
    const metrics = await screen.findByTestId("audit-session-metrics")
    expect(metrics).toHaveTextContent("2m 5s")
    expect(metrics).toHaveTextContent("512 B")
    expect(metrics).toHaveTextContent("4.0 KiB")
  })

  it("loads dynamic plugins from /api/v1/plugins, supports Detail Sheet copy & deep-links, and localizes in Chinese", async () => {
    const writeText = vi.fn(async (_text: string) => undefined)
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText },
      configurable: true,
    })

    const apiFetch = vi.fn(async (path: string) => {
      if (path === "/api/v1/plugins") {
        return {
          plugins: [
            { id: "proxmox", name: "Proxmox VE", frontend: { ui_mode: "esm", nav: [{ label: "Proxmox", label_zh: "Proxmox" }] } },
            { id: "edge_health", name: "Edge Health", frontend: { ui_mode: "esm", nav: [{ label: "Edge Health", label_zh: "边缘健康" }] } },
            { id: "storage_backup", name: "Storage & Backup", frontend: { ui_mode: "esm", nav: [{ label: "Storage & Backup", label_zh: "存储与备份" }] } },
            { id: "docker_compose", name: "Docker Compose", frontend: { ui_mode: "esm", nav: [{ label: "Docker", label_zh: "Docker" }] } },
            { id: "dns_cache_ops", name: "DNS Diagnostics", frontend: { ui_mode: "schema", nav: [{ label: "DNS Diagnostics", label_zh: "DNS 诊断" }] } },
            { id: "endpoint_triage", name: "Endpoint Triage", frontend: { ui_mode: "schema", nav: [{ label: "Endpoint Triage", label_zh: "端点排障" }] } },
            { id: "backup_verify", name: "Backup Verify", frontend: { ui_mode: "schema", nav: [{ label: "Backup Verify", label_zh: "备份校验" }] } },
            { id: "custom_diag", name: "Custom Diag", frontend: { ui_mode: "schema", nav: [{ label: "Custom Diag", label_zh: "自定义诊断" }] } },
          ],
        }
      }
      if (path === "/plugins/ops_audit/summary") {
        return {
          persistent: true,
          total_entries: 2,
          last_24h: { total: 2, succeeded: 2, failed: 0, blocked: 0 },
        }
      }
      if (path.startsWith("/plugins/ops_audit/entries?")) {
        return {
          total: 2,
          entries: [
            {
              id: "aud-pve-104",
              occurred_at: "2026-11-28T11:00:00Z",
              actor: "operator",
              plugin_id: "proxmox",
              action_id: "lxc.terminal",
              target: "pve/lxc/104",
              risk: "sensitive",
              status: "succeeded",
              summary: "Closed LXC terminal session on pve/lxc/104 (duration 3.182s)",
              metadata: { duration_seconds: 3.182 },
            },
            {
              id: "aud-edge-1",
              occurred_at: "2026-11-28T10:50:00Z",
              actor: "operator",
              plugin_id: "edge_health",
              action_id: "edge_health.probe_now",
              target: "all",
              risk: "safe",
              status: "succeeded",
              summary: "Probed 4 endpoint(s), 2 TLS cert(s), 2 DNS check(s)",
              metadata: { targets_total: 4 },
            },
          ],
        }
      }
      if (path === "/plugins/ops_audit/entries/aud-pve-104") {
        return {
          id: "aud-pve-104",
          occurred_at: "2026-11-28T11:00:00Z",
          actor: "operator",
          plugin_id: "proxmox",
          action_id: "lxc.terminal",
          target: "pve/lxc/104",
          risk: "sensitive",
          status: "succeeded",
          summary: "Closed LXC terminal session on pve/lxc/104 (duration 3.182s)",
          metadata: { duration_seconds: 3.182 },
        }
      }
      throw new Error(`Unexpected path: ${path}`)
    })
    resetTestSdk({ locale: "zh", apiFetch })

    const Page = plugin.routes![0].element
    render(<Page pluginId="ops_audit" />)

    const table = await screen.findByTestId("audit-entries-table")
    expect(table).toHaveTextContent("关闭 LXC 终端 · pve/lxc/104（耗时 3.182 秒）")
    expect(table).toHaveTextContent("已探测 4 个端点、2 份 TLS 证书、2 项 DNS 检查")
    expect(table).toHaveTextContent("边缘健康")
    expect(table).toHaveTextContent("立即探测")

    // Verify dynamic plugin dropdown contains installed plugins + localized labels.
    const pluginSelect = screen.getByLabelText("插件") as HTMLSelectElement
    await waitFor(() => {
      expect(Array.from(pluginSelect.options).some((opt) => opt.value === "custom_diag")).toBe(true)
    })
    const customOpt = Array.from(pluginSelect.options).find((opt) => opt.value === "custom_diag")
    expect(customOpt?.textContent).toBe("自定义诊断")

    // Open Detail Sheet and test Copy ID, Copy JSON, and Proxmox deep-link.
    fireEvent.click(screen.getByText("pve/lxc/104"))
    const sheet = await screen.findByTestId("audit-entry-detail")
    const link = within(sheet).getByTestId("audit-resource-link")
    expect(link).toHaveAttribute("href", "/p/proxmox?vmid=104")
    expect(link).toHaveTextContent("前往 Proxmox VE 查看")

    fireEvent.click(within(sheet).getByTestId("audit-copy-id"))
    await waitFor(() => {
      expect(writeText).toHaveBeenCalledWith("aud-pve-104")
    })
    expect(within(sheet).getByTestId("audit-copy-id")).toHaveTextContent("已复制")

    fireEvent.click(within(sheet).getByTestId("audit-copy-json"))
    await waitFor(() => {
      expect(writeText).toHaveBeenCalledTimes(2)
    })
    expect(JSON.parse(String(writeText.mock.calls[1][0]))).toMatchObject({
      id: "aud-pve-104",
      plugin_id: "proxmox",
      target: "pve/lxc/104",
    })
    expect(within(sheet).getByTestId("audit-copy-json")).toHaveTextContent("已复制")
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

  it("formats known audit summaries cleanly in Chinese and keeps custom fallback", async () => {
    const apiFetch = vi.fn(async (path: string) => {
      if (path === "/plugins/ops_audit/summary") {
        return {
          persistent: true,
          total_entries: 3,
          last_24h: { total: 3, succeeded: 3, failed: 0, blocked: 0 },
        }
      }
      if (path.startsWith("/plugins/ops_audit/entries?")) {
        return {
          total: 3,
          entries: [
            {
              id: "aud-1",
              occurred_at: "2026-11-27T12:00:00Z",
              actor: "operator",
              plugin_id: "proxmox",
              action_id: "lxc.terminal.open",
              target: "pve/106",
              risk: "sensitive",
              status: "succeeded",
              summary: "Opened LXC terminal session on pve/106",
              metadata: {},
            },
            {
              id: "aud-2",
              occurred_at: "2026-11-27T12:05:00Z",
              actor: "operator",
              plugin_id: "proxmox",
              action_id: "lxc.terminal.close",
              target: "pve/106",
              risk: "safe",
              status: "succeeded",
              summary: "Closed LXC terminal session on pve/106",
              metadata: {},
            },
            {
              id: "aud-3",
              occurred_at: "2026-11-27T12:06:00Z",
              actor: "operator",
              plugin_id: "custom",
              action_id: "custom.action",
              target: "widget/1",
              risk: "safe",
              status: "succeeded",
              summary: "Custom action note",
              metadata: {},
            },
          ],
        }
      }
      throw new Error(`Unexpected path: ${path}`)
    })
    resetTestSdk({ locale: "zh", apiFetch })

    const Page = plugin.routes![0].element
    render(<Page pluginId="ops_audit" />)

    const table = await screen.findByTestId("audit-entries-table")
    expect(table).toHaveTextContent("打开 LXC 终端 · pve/106")
    expect(table).toHaveTextContent("关闭 LXC 终端 · pve/106")
    expect(table).toHaveTextContent("Custom action note")
    expect(screen.getByTestId("page-header-meta")).toHaveTextContent("共 3 条")
  })

  it("localizes runbook, infra, and lifecycle summaries cleanly in Chinese", () => {
    expect(formatAuditSummary("Closed LXC terminal session on pve-01/lxc/104 (duration 3.182s)", "zh")).toBe(
      "关闭 LXC 终端 · pve-01/lxc/104（耗时 3.182 秒）",
    )
    expect(formatAuditSummary("Closed pod exec session on default/web-0 (duration 12.5s, 120B in, 2048B out)", "zh")).toBe(
      "关闭 Pod 终端 · default/web-0（耗时 12.5 秒，输入 120B，输出 2048B）",
    )
    expect(formatAuditSummary("example.com (A) matched expected 2 IP(s)", "zh")).toBe(
      "example.com (A) 匹配预期 2 个 IP",
    )
    expect(formatAuditSummary("HTTP 200 matched expected 200 (18.4 ms)", "zh")).toBe(
      "HTTP 200 符合预期 200（18.4 ms）",
    )
    expect(formatAuditSummary("Checked 2 mounts, 3 pools, 4 backups (1 issues)", "zh")).toBe(
      "已检查 2 个挂载点、3 个存储池、4 项备份（1 个异常）",
    )
    expect(formatAuditSummary("Recreated stack 'media' (3 container(s) restarted)", "zh")).toBe(
      "已重建编排栈 media（已重启 3 个容器）",
    )
    expect(formatAuditSummary("Plugin edge_health start succeeded (state=running)", "zh")).toBe(
      "插件 边缘健康 启动（成功）",
    )
    expect(formatAuditSummary("Runbook dns.lookup_compare completed", "zh")).toBe(
      "运维剧本 DNS 解析对比 执行完成",
    )
    expect(formatAuditSummary("Probe edge gateway", "zh")).toBe("探测 · edge gateway")
    expect(formatAuditSummary("Check backup SLA", "zh")).toBe("检查 · backup SLA")

    expect(localizePluginName("edge_health", "zh")).toBe("边缘健康")
    expect(localizePluginName("storage_backup", "zh")).toBe("存储与备份")
    expect(localizeActionLabel("dns.lookup_compare", "zh")).toBe("DNS 解析对比")
  })

  it("resolves smart resource deep-links and counts CSV records accurately", () => {
    const baseEntry = {
      id: "aud-1",
      occurred_at: "2026-11-28T12:00:00Z",
      actor: "operator",
      risk: "safe" as const,
      status: "succeeded" as const,
      summary: "ok",
      metadata: {},
    }

    expect(
      resolveAuditResourceLink({ ...baseEntry, plugin_id: "proxmox", action_id: "lxc.terminal", target: "pve/lxc/104" }),
    ).toEqual({ pluginId: "proxmox", to: "?vmid=104", kind: "resource" })
    expect(
      resolveAuditResourceLink({ ...baseEntry, plugin_id: "proxmox", action_id: "start", target: "vm/104" }),
    ).toEqual({ pluginId: "proxmox", to: "?vmid=104", kind: "resource" })
    expect(
      resolveAuditResourceLink({ ...baseEntry, plugin_id: "kubernetes", action_id: "pod.exec", target: "default/web-0" }),
    ).toEqual({ pluginId: "kubernetes", to: "?tab=pods&ns=default&q=web-0", kind: "resource" })
    expect(
      resolveAuditResourceLink({ ...baseEntry, plugin_id: "kubernetes", action_id: "rollout_restart", target: "deployment/prod/api" }),
    ).toEqual({ pluginId: "kubernetes", to: "?tab=workloads&ns=prod&q=api", kind: "resource" })
    expect(
      resolveAuditResourceLink({ ...baseEntry, plugin_id: "gitops_argocd", action_id: "argocd.sync", target: "guestbook" }),
    ).toEqual({ pluginId: "gitops_argocd", to: "?app=guestbook", kind: "resource" })
    expect(
      resolveAuditResourceLink({ ...baseEntry, plugin_id: "edge_health", action_id: "edge_health.probe_now", target: "all" }),
    ).toEqual({ pluginId: "edge_health", to: "", kind: "plugin" })
    expect(
      resolveAuditResourceLink({ ...baseEntry, plugin_id: "platform", action_id: "plugin.restart", target: "proxmox", metadata: { target_plugin: "proxmox" } }),
    ).toEqual({ pluginId: "proxmox", to: "", kind: "plugin" })
    expect(
      resolveAuditResourceLink({ ...baseEntry, plugin_id: "ops_audit", action_id: "export", target: "all" }),
    ).toBeNull()

    expect(countCsvRecords("")).toBe(0)
    expect(countCsvRecords("id,summary\n")).toBe(0)
    expect(countCsvRecords('id,summary\naud-1,"line1\nline2"\naud-2,"ok"\n')).toBe(2)
  })
})
