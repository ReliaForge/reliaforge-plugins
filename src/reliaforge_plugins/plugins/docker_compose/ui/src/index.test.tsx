import { fireEvent, render, screen, within } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import plugin from "./index"
import { resetTestSdk } from "./test/setup"

describe("docker_compose plugin UI", () => {
  beforeEach(() => {
    resetTestSdk()
  })

  it("exports valid v1 plugin descriptor with meta", () => {
    expect(plugin.apiVersion).toBe("v1")
    expect(plugin.id).toBe("docker_compose")
    expect(plugin.meta?.name).toBe("Docker Compose")
    expect(plugin.meta?.nameZh).toBe("Docker Compose")
    expect(plugin.routes).toHaveLength(1)
  })

  it("renders unconfigured state with PageHeader, refresh button, and copyable socket-proxy snippet (EN & ZH)", async () => {
    const writeText = vi.fn(async () => undefined)
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText },
      configurable: true,
    })

    const apiFetch = vi.fn(async () => ({
      configured: false,
      read_only: true,
      stacks_total: 0,
      stacks_healthy: 0,
      containers_total: 0,
      containers_running: 0,
      containers_unhealthy: 0,
      containers_exited: 0,
      issues: [],
    }))
    resetTestSdk({ apiFetch })

    const Page = plugin.routes![0].element
    const { unmount } = render(<Page pluginId="docker_compose" />)

    expect(await screen.findByTestId("empty-state")).toHaveTextContent(
      "Docker Engine not configured",
    )
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Docker Compose")
    expect(screen.getByTestId("page-header-meta")).toHaveTextContent("Not configured")
    const refreshBtn = screen.getByRole("button", { name: "Refresh" })
    fireEvent.click(refreshBtn)
    expect(apiFetch).toHaveBeenCalledTimes(2)

    const snippet = screen.getByTestId("docker-socket-proxy-snippet")
    expect(snippet).toHaveTextContent(
      "RELIAFORGE_DOCKER_COMPOSE_API_URL=http://docker-socket-proxy:2375",
    )
    expect(snippet).toHaveClass("max-w-full", "overflow-x-auto")
    expect(snippet).toHaveTextContent('CONTAINERS: "1"')
    expect(snippet).toHaveTextContent('IMAGES: "1"')
    expect(snippet).toHaveTextContent('INFO: "1"')
    expect(snippet).toHaveTextContent('POST: "0"')

    const setupGuide = screen.getByTestId("docker-setup-guide")
    expect(setupGuide).toHaveClass("min-w-0", "max-w-full", "overflow-hidden")
    expect(screen.getByTestId("docker-setup-local-note")).toHaveClass(
      "min-w-0",
      "break-words",
      "[overflow-wrap:anywhere]",
    )

    fireEvent.click(screen.getByRole("button", { name: "Copy snippet" }))
    expect(writeText).toHaveBeenCalledWith(expect.stringContaining("POST: \"0\""))
    unmount()

    resetTestSdk({ locale: "zh", apiFetch })
    render(<Page pluginId="docker_compose" />)
    expect(await screen.findByTestId("page-header-meta")).toHaveTextContent("未配置")
    expect(screen.getByTestId("docker-setup-guide")).toHaveTextContent("只读 Docker Socket 代理快速接入")
    expect(screen.getByRole("button", { name: "复制配置" })).toBeInTheDocument()
  })

  it("renders sorted Stack Cards, CPU/Mem column, SSE timestamps toggle, diff sheet, and 2-step action flow", async () => {
    const apiFetch = vi.fn(async (path: string, options?: { method?: string }) => {
      if (path === "/plugins/docker_compose/summary") {
        return {
          configured: true,
          read_only: false,
          stacks_total: 3,
          stacks_healthy: 1,
          containers_total: 3,
          containers_running: 3,
          containers_unhealthy: 1,
          containers_exited: 0,
          issues: [
            {
              id: "stack_degraded:zeta-core",
              kind: "stack_degraded",
              target: "zeta-core",
              severity: "danger",
              detail: "2/2 running, 1 unhealthy",
            },
          ],
        }
      }
      if (path === "/plugins/docker_compose/stacks") {
        return {
          configured: true,
          read_only: false,
          stacks: [
            {
              name: "alpha-ok",
              status: "healthy",
              containers_total: 1,
              containers_running: 1,
              containers_unhealthy: 0,
              containers_exited: 0,
              services: ["web"],
              config_files: ["/srv/stacks/alpha-ok/compose.yaml"],
              working_dir: "/srv/stacks/alpha-ok",
              has_compose_file: true,
              drift_detected: false,
              allowed_actions: ["restart_stack", "pull_stack", "recreate_stack"],
            },
            {
              name: "mid-drift",
              status: "healthy",
              containers_total: 1,
              containers_running: 1,
              containers_unhealthy: 0,
              containers_exited: 0,
              services: ["cache"],
              config_files: ["/srv/stacks/mid-drift/compose.yaml"],
              working_dir: "/srv/stacks/mid-drift",
              has_compose_file: true,
              drift_detected: true,
              allowed_actions: ["restart_stack", "pull_stack", "recreate_stack"],
            },
            {
              name: "zeta-core",
              status: "degraded",
              containers_total: 2,
              containers_running: 2,
              containers_unhealthy: 1,
              containers_exited: 0,
              services: ["api", "db"],
              config_files: ["/srv/stacks/zeta-core/compose.yaml"],
              working_dir: "/srv/stacks/zeta-core",
              has_compose_file: true,
              drift_detected: true,
              allowed_actions: ["restart_stack", "pull_stack", "recreate_stack"],
            },
          ],
        }
      }
      if (path === "/plugins/docker_compose/containers") {
        return {
          configured: true,
          read_only: false,
          containers: [
            {
              id: "aabbccddeeff00112233445566778899",
              short_id: "aabbccddeeff",
              name: "core-api-1",
              image: "ghcr.io/example/api:1.2.0",
              state: "running",
              health_status: "healthy",
              status_text: "Up 3 hours (healthy)",
              project: "zeta-core",
              service: "api",
              created_at: "2026-11-28T00:00:00Z",
              ports: ["8080->8080/tcp", "8443->8443/tcp"],
              cpu_percent: 12.5,
              mem_usage_bytes: 134217728,
              mem_limit_bytes: 1073741824,
              mem_percent: 12.5,
              allowed_actions: ["start", "stop", "restart"],
              exec_allowed: true,
            },
            {
              id: "11223344556677889900aabbccddeeff",
              short_id: "112233445566",
              name: "alpha-ok-web-1",
              image: "nginx:1.27",
              state: "running",
              health_status: "none",
              status_text: "Up 1 hour",
              project: "alpha-ok",
              service: "web",
              created_at: "2026-11-28T00:00:00Z",
              ports: [],
              cpu_percent: null,
              mem_usage_bytes: null,
              allowed_actions: ["start", "stop", "restart"],
              exec_allowed: false,
            },
          ],
        }
      }
      if (path === "/plugins/docker_compose/stacks/zeta-core/diff") {
        return {
          project: "zeta-core",
          compose_file: "zeta-core/compose.yaml",
          has_changes: true,
          unified_diff:
            "--- running/zeta-core\n+++ zeta-core/compose.yaml\n@@ -1,2 +1,2 @@\n-    image: ghcr.io/example/api:1.2.0\n+    image: ghcr.io/example/api:1.3.0",
          summary: "1 service(s) changed: api",
          services_changed: ["api"],
          redacted_envs: ["API_TOKEN"],
        }
      }
      if (path === "/plugins/docker_compose/containers/aabbccddeeff00112233445566778899") {
        return {
          id: "aabbccddeeff00112233445566778899",
          short_id: "aabbccddeeff",
          name: "core-api-1",
          image: "ghcr.io/example/api:1.2.0",
          state: "running",
          health_status: "healthy",
          status_text: "running",
          project: "zeta-core",
          service: "api",
          created_at: "2026-11-28T00:00:00Z",
          started_at: "2026-11-28T01:00:00Z",
          restart_count: 1,
          exit_code: 0,
          command: ["uvicorn", "app:main"],
          ports: ["8080->8080/tcp"],
          cpu_percent: 12.5,
          mem_usage_bytes: 134217728,
          mem_limit_bytes: 1073741824,
          mem_percent: 12.5,
          net_rx_bytes: 2048,
          net_tx_bytes: 4096,
          pids: 10,
          mounts: [{ type: "bind", source: "/srv/data", destination: "/data", mode: "rw", rw: true }],
          networks: [{ name: "core_default", ip_address: "198.51.100.12", mac_address: "", aliases: [] }],
          env_keys: ["APP_ENV", "API_TOKEN"],
          labels: { "com.docker.compose.project": "zeta-core" },
          allowed_actions: ["start", "stop", "restart"],
          exec_allowed: true,
        }
      }
      if (path === "/plugins/docker_compose/actions/preview" && options?.method === "POST") {
        return {
          token: "example-token-placeholder",
          action_id: "restart",
          target_type: "container",
          target: "core-api-1",
          risk: "reversible",
          summary: "Run Docker 'restart' on container 'core-api-1'",
          warnings: [],
          expires_at: "2026-11-28T12:10:00Z",
        }
      }
      if (path === "/plugins/docker_compose/actions/execute" && options?.method === "POST") {
        return {
          audit_id: "aud-0011",
          action_id: "restart",
          target: "core-api-1",
          status: "succeeded",
          message: "Docker restart completed for core-api-1",
          details: { upstream_status: 204 },
        }
      }
      throw new Error(`Unexpected call: ${path}`)
    })
    resetTestSdk({ apiFetch })

    const Page = plugin.routes![0].element
    render(<Page pluginId="docker_compose" />)

    // StatGrid tiles all have detail lines
    const statTiles = await screen.findAllByTestId("stat-tile")
    expect(statTiles).toHaveLength(4)
    expect(statTiles[2]).toHaveTextContent("All healthchecks passing")
    expect(statTiles[3]).toHaveTextContent("2 stack(s) with drift")

    // Stack Cards grid sorts degraded -> drifted -> healthy
    const stacksGrid = await screen.findByTestId("docker-stacks-grid")
    const cardHeadings = Array.from(stacksGrid.querySelectorAll("h2")).map((el) => el.textContent)
    expect(cardHeadings).toEqual(["zeta-core", "mid-drift", "alpha-ok"])

    const coreCard = screen.getByTestId("docker-stack-card-zeta-core")
    expect(coreCard).toHaveTextContent("Drift detected")
    fireEvent.click(within(coreCard).getByRole("button", { name: "Diff" }))
    const diffSheet = await screen.findByTestId("docker-stack-diff-sheet")
    expect(diffSheet).toHaveTextContent("1 service(s) changed: api")
    expect(diffSheet).toHaveTextContent("Redacted secrets: API_TOKEN")
    expect(screen.getByTestId("code-diff-viewer")).toHaveTextContent("ghcr.io/example/api:1.3.0")
    fireEvent.click(screen.getByRole("button", { name: "Close" }))

    // Switch to Containers tab, verify CPU/Mem column, single status pill, SSE timestamps toggle, Exec & Restart
    fireEvent.click(screen.getByRole("tab", { name: "Containers" }))
    const containersTable = await screen.findByTestId("docker-containers-table")
    expect(containersTable).toHaveTextContent("core-api-1")
    expect(containersTable).toHaveTextContent("12.5% · 128.0 MiB")
    const firstRow = containersTable.querySelector("tbody tr")!
    expect(firstRow.querySelectorAll("[data-status]")).toHaveLength(1)

    fireEvent.click(screen.getByText("core-api-1"))
    expect(await screen.findByTestId("docker-container-overview")).toHaveTextContent("12.5%")
    expect(screen.getByTestId("docker-container-overview")).toHaveTextContent("API_TOKEN")

    fireEvent.click(screen.getByRole("tab", { name: "Logs" }))
    const logViewer = await screen.findByTestId("log-viewer")
    expect(logViewer).toHaveAttribute(
      "data-stream-url",
      "/plugins/docker_compose/containers/aabbccddeeff00112233445566778899/logs/stream?tail=200&timestamps=true",
    )
    expect(screen.getByTestId("parsed-sse-sample")).toHaveTextContent("parsed-docker-sse")

    // Toggling Timestamps genuinely updates SSE streamUrl
    fireEvent.click(screen.getByLabelText("Timestamps"))
    expect(await screen.findByTestId("log-viewer")).toHaveAttribute(
      "data-stream-url",
      "/plugins/docker_compose/containers/aabbccddeeff00112233445566778899/logs/stream?tail=200&timestamps=false",
    )

    fireEvent.click(screen.getByRole("tab", { name: "Terminal" }))
    const terminal = await screen.findByTestId("terminal-pane")
    expect(terminal).toHaveAttribute(
      "data-ws-url",
      "ws://127.0.0.1/api/v1/plugins/docker_compose/ws/containers/aabbccddeeff00112233445566778899/exec?shell=%2Fbin%2Fsh",
    )
    fireEvent.click(screen.getByRole("button", { name: "Close" }))

    // 2-step preview -> execute action flow
    const apiActionButtons = within(firstRow as HTMLElement).getByRole("button", {
      name: "More actions",
    })
    fireEvent.click(apiActionButtons)
    fireEvent.click(screen.getByRole("menuitem", { name: "Restart" }))
    expect(await screen.findByRole("dialog")).toHaveTextContent(
      "Run Docker 'restart' on container 'core-api-1'",
    )
    fireEvent.click(screen.getByText("Execute"))
    expect(await screen.findByTestId("docker-action-notice")).toHaveTextContent("aud-0011")
  })

  it("shows neutral dash when stacks_total === 0, localizes ZH action titles, and keeps ConfirmActionDialog open on error", async () => {
    const apiFetch = vi.fn(async (path: string, options?: { method?: string; body?: unknown }) => {
      if (path === "/plugins/docker_compose/summary") {
        return {
          configured: true,
          read_only: false,
          stacks_total: 1,
          stacks_healthy: 1,
          containers_total: 1,
          containers_running: 1,
          containers_unhealthy: 0,
          containers_exited: 0,
          issues: [],
        }
      }
      if (path === "/plugins/docker_compose/stacks") {
        return {
          configured: true,
          read_only: false,
          stacks: [
            {
              name: "media",
              status: "healthy",
              containers_total: 1,
              containers_running: 1,
              containers_unhealthy: 0,
              containers_exited: 0,
              services: ["jellyfin"],
              config_files: [],
              working_dir: "",
              has_compose_file: false,
              drift_detected: false,
              allowed_actions: ["restart_stack", "pull_stack", "recreate_stack"],
            },
          ],
        }
      }
      if (path === "/plugins/docker_compose/containers") {
        return {
          configured: true,
          read_only: false,
          containers: [
            {
              id: "1122334455667788",
              short_id: "112233445566",
              name: "media-jellyfin-1",
              image: "jellyfin/jellyfin:latest",
              state: "running",
              health_status: "none",
              status_text: "Up 1 hour",
              project: "media",
              service: "jellyfin",
              created_at: "2026-11-28T00:00:00Z",
              ports: [],
              allowed_actions: ["restart"],
              exec_allowed: false,
            },
          ],
        }
      }
      if (path.startsWith("/plugins/docker_compose/containers/1122334455667788/logs?")) {
        return {
          container_id: "1122334455667788",
          container_name: "media-jellyfin-1",
          lines: [
            { timestamp: "2026-11-28T10:00:00Z", stream: "stdout", message: "snapshot-log-line" },
          ],
        }
      }
      if (path === "/plugins/docker_compose/actions/preview" && options?.method === "POST") {
        const body = options.body as { action: string }
        return {
          token: "example-token-placeholder",
          action_id: body.action,
          target_type: "stack",
          target: "media",
          risk: "sensitive",
          summary: "Recreate/restart Docker Compose stack 'media'",
          warnings: ["Sequentially restarts 1 container(s) in stack 'media'."],
          expires_at: "2026-11-28T12:10:00Z",
        }
      }
      if (path === "/plugins/docker_compose/actions/execute" && options?.method === "POST") {
        return {
          audit_id: "aud-err-9",
          action_id: "recreate_stack",
          target: "media",
          status: "failed",
          message: "Docker returned HTTP 500 restarting media-jellyfin-1",
          details: {},
        }
      }
      throw new Error(`Unexpected call: ${path}`)
    })
    resetTestSdk({ locale: "zh", apiFetch })

    const Page = plugin.routes![0].element
    render(<Page pluginId="docker_compose" />)

    const card = await screen.findByTestId("docker-stack-card-media")
    fireEvent.click(within(card).getByRole("button", { name: "重建" }))

    const dialog = await screen.findByRole("dialog")
    expect(dialog).toHaveTextContent("确认执行 Docker 操作: 重建栈")
    expect(dialog).not.toHaveTextContent("recreate_stack")

    // On execution failure, dialog MUST stay open and display error inside dialog
    fireEvent.click(within(dialog).getByText("确认执行"))
    const alert = await within(dialog).findByRole("alert")
    expect(alert).toHaveTextContent("Docker returned HTTP 500 restarting media-jellyfin-1")
    expect(screen.getByRole("dialog")).toBeInTheDocument()

    fireEvent.click(within(dialog).getByText("取消"))
    expect(screen.queryByRole("dialog")).toBeNull()

    // Switch to Containers tab, open Logs, disable live stream -> snapshot logs fetched
    fireEvent.click(screen.getByRole("tab", { name: "容器" }))
    fireEvent.click(await screen.findByRole("button", { name: "日志" }))
    fireEvent.click(await screen.findByLabelText("实时流"))
    expect(await screen.findByTestId("log-viewer")).toHaveTextContent("snapshot-log-line")
    expect(screen.queryByRole("tab", { name: "终端" })).toBeNull()
  })

  it("renders Chinese read-only mode and neutral dash tile when stacks_total === 0", async () => {
    const apiFetch = vi.fn(async (path: string) => {
      if (path === "/plugins/docker_compose/summary") {
        return {
          configured: true,
          read_only: true,
          stacks_total: 0,
          stacks_healthy: 0,
          containers_total: 0,
          containers_running: 0,
          containers_unhealthy: 0,
          containers_exited: 0,
          issues: [],
        }
      }
      if (path === "/plugins/docker_compose/stacks") {
        return {
          configured: true,
          read_only: true,
          stacks: [
            {
              name: "infra",
              status: "healthy",
              containers_total: 1,
              containers_running: 1,
              containers_unhealthy: 0,
              containers_exited: 0,
              services: ["caddy"],
              config_files: [],
              working_dir: "",
              has_compose_file: false,
              allowed_actions: [],
            },
          ],
        }
      }
      if (path === "/plugins/docker_compose/containers") {
        return { configured: true, read_only: true, containers: [] }
      }
      throw new Error(`Unexpected call: ${path}`)
    })
    resetTestSdk({ locale: "zh", apiFetch })

    const Page = plugin.routes![0].element
    render(<Page pluginId="docker_compose" />)

    const card = await screen.findByTestId("docker-stack-card-infra")
    expect(screen.getByTestId("page-header-meta")).toHaveTextContent("只读")
    expect(within(card).getByRole("button", { name: "重启" })).toBeDisabled()
    expect(within(card).getByRole("button", { name: "拉取" })).toBeDisabled()
    expect(within(card).getByRole("button", { name: "重建" })).toBeDisabled()

    const tiles = screen.getAllByTestId("stat-tile")
    expect(tiles[0]).toHaveTextContent("—")
    expect(tiles[0]).toHaveAttribute("tone", "default")
    expect(tiles[0]).toHaveTextContent("暂无编排栈")
    expect(tiles[1]).toHaveTextContent("—")
  })
})
