import { fireEvent, render, screen, waitFor } from "@testing-library/react"
import { MemoryRouter } from "react-router-dom"
import { beforeEach, describe, expect, it, vi } from "vitest"
import plugin from "./index"
import { resetTestSdk } from "./test/setup"
import { formatManifestYaml } from "./urlHelpers"

describe("kubernetes plugin UI", () => {
  beforeEach(() => {
    resetTestSdk()
  })

  it("exports valid v1 plugin descriptor with meta", () => {
    expect(plugin.apiVersion).toBe("v1")
    expect(plugin.id).toBe("kubernetes")
    expect(plugin.meta?.name).toBe("Kubernetes")
    expect(plugin.meta?.nameZh).toBe("Kubernetes")
    expect(plugin.routes).toHaveLength(1)
  })

  it("folds single node into StatGrid, renders Sheet inspect flows, highlights pod restarts, and loads network/events", async () => {
    const apiFetch = vi.fn(async (path: string, options?: { method?: string }) => {
      if (path === "/plugins/kubernetes/targets") {
        return {
          default_target: "default",
          targets: [{ id: "default", label: "homelab-k3s", status: "healthy", is_default: true }],
        }
      }
      if (path === "/plugins/kubernetes/summary") {
        return {
          cluster_name: "homelab-k3s",
          configured: true,
          read_only: false,
          links: [{ label: "Headlamp", href: "https://ops.example.com" }],
          nodes: [
            {
              name: "node-01",
              ready: true,
              version: "v1.35.5+k3s1",
              roles: ["control-plane"],
              internal_ip: "198.51.100.10",
              cpu_usage_cores: 0.42,
              cpu_capacity_cores: 8,
              mem_usage_bytes: 8000000000,
              mem_capacity_bytes: 16000000000,
            },
          ],
          counts: { namespaces: 2, pods_running: 3, pods_total: 3, deployments: 1, warning_events: 1 },
        }
      }
      if (path === "/plugins/kubernetes/namespaces") {
        return { namespaces: [{ name: "default", phase: "Active", pod_count: 3, actions_allowed: true }] }
      }
      if (path.startsWith("/plugins/kubernetes/workloads")) {
        return {
          workloads: [
            {
              kind: "Deployment",
              namespace: "default",
              name: "web",
              ready: 1,
              desired: 1,
              status: "healthy",
              images: ["registry.example.com/web:1.0"],
              gitops_managed: true,
              gitops_app: "web-app",
              allowed_actions: ["rollout_restart", "scale"],
              created_at: "2026-11-01T00:00:00Z",
            },
          ],
        }
      }
      if (path === "/plugins/kubernetes/resources/Deployment/default/web/manifest") {
        return {
          kind: "Deployment",
          namespace: "default",
          name: "web",
          redacted_fields: ["metadata.managedFields", "data.tls.key"],
          manifest: { metadata: { name: "web" } },
        }
      }
      if (path === "/plugins/kubernetes/actions/preview" && options?.method === "POST") {
        return {
          token: "example-token-placeholder",
          action_id: "rollout_restart",
          target: "Deployment/default/web",
          risk: "reversible",
          summary: "Rollout restart Deployment/default/web",
          warnings: [],
          expires_at: "2026-11-27T12:10:00Z",
        }
      }
      if (path.startsWith("/plugins/kubernetes/pods")) {
        return {
          pods: [
            {
              namespace: "default",
              name: "web-abc",
              phase: "Running",
              ready: "1/1",
              restarts: 25,
              node_name: "node-01",
              pod_ip: "198.51.100.20",
              containers: ["app"],
              exec_allowed: true,
              delete_allowed: true,
              created_at: "2026-11-01T00:00:00Z",
            },
          ],
        }
      }
      if (path.startsWith("/plugins/kubernetes/network")) {
        return {
          gateway_api_available: true,
          cert_manager_available: true,
          services: [{ namespace: "default", name: "web", type: "ClusterIP", cluster_ip: "198.51.100.30", ports: ["80/TCP"] }],
          http_routes: [{ namespace: "default", name: "web", hostnames: ["web.example.com"], gateways: ["gateway/main"], accepted: true }],
          certificates: [{ namespace: "default", name: "tls", ready: true, not_after: "2027-02-01T00:00:00Z" }],
        }
      }
      if (path.startsWith("/plugins/kubernetes/storage")) {
        return {
          pvcs: [
            {
              namespace: "default",
              name: "data",
              phase: "Bound",
              capacity: "10Gi",
              storage_class: "local-path",
              capacity_bytes: 10737418240,
              used_bytes: 2684354560,
              used_percent: 25,
            },
          ],
        }
      }
      if (path.startsWith("/plugins/kubernetes/events")) {
        return {
          events: [{ namespace: "default", type: "Warning", reason: "BackOff", involved_object: "Pod/web-abc", message: "Back-off", count: 2, last_seen: "2026-11-27T12:00:00Z" }],
        }
      }
      throw new Error(`Unexpected path: ${path}`)
    })
    resetTestSdk({ apiFetch })

    const Page = plugin.routes![0].element
    render(<Page pluginId="kubernetes" />)

    const countsBar = await screen.findByTestId("k8s-counts-bar")
    expect(countsBar).toContainElement(screen.getByTestId("k8s-nodes-grid"))
    expect(countsBar).toHaveTextContent("node-01")
    expect(countsBar).toHaveTextContent("CPU 5% · Mem 50%")
    expect(screen.queryByTestId("target-switcher")).not.toBeInTheDocument()

    const workloadsTable = await screen.findByTestId("k8s-workloads-table")
    expect(workloadsTable).toHaveTextContent("web-app")
    expect(workloadsTable).not.toHaveTextContent("Argo CD: web-app")
    expect(screen.getByRole("link", { name: "web-app" })).toHaveAttribute(
      "href",
      "/p/gitops_argocd?app=web-app",
    )

    fireEvent.click(screen.getByRole("button", { name: "Manifest" }))
    const manifestSheet = await screen.findByTestId("k8s-manifest-drawer")
    expect(manifestSheet).toHaveTextContent("managedFields hidden")
    expect(manifestSheet).toHaveTextContent("Redacted sensitive fields: data.tls.key")
    expect(manifestSheet).toHaveTextContent("name: web")
    fireEvent.click(screen.getByRole("button", { name: "JSON" }))
    expect(manifestSheet).toHaveTextContent('"name": "web"')
    fireEvent.click(screen.getByRole("button", { name: "Close" }))

    fireEvent.click(screen.getByRole("button", { name: "More actions" }))
    fireEvent.click(screen.getByRole("menuitem", { name: "Restart" }))
    expect(await screen.findByRole("dialog")).toHaveTextContent("managed by Argo CD (web-app)")
    fireEvent.click(screen.getByText("Cancel"))

    fireEvent.click(screen.getByRole("tab", { name: "Pods" }))
    const podsTable = await screen.findByTestId("k8s-pods-table")
    expect(podsTable).toHaveTextContent("web-abc")
    const restartsBadge = screen.getByText("25")
    expect(restartsBadge).toHaveClass("text-danger-ink")

    fireEvent.click(screen.getByRole("button", { name: "Logs" }))
    const logViewer = await screen.findByTestId("log-viewer")
    expect(logViewer).toHaveAttribute(
      "data-stream-url",
      "/plugins/kubernetes/pods/default/web-abc/logs/stream?container=app&tail_lines=200&previous=false",
    )
    expect(screen.getByTestId("parsed-sse-sample")).toHaveTextContent("parsed-sse-line")

    fireEvent.click(screen.getByRole("tab", { name: "Terminal" }))
    const terminal = await screen.findByTestId("terminal-pane")
    expect(terminal).toHaveAttribute(
      "data-ws-url",
      "ws://127.0.0.1/api/v1/plugins/kubernetes/ws/pods/default/web-abc/exec?container=app&shell=%2Fbin%2Fsh",
    )
    fireEvent.click(screen.getByRole("button", { name: "Close" }))

    fireEvent.click(screen.getByRole("tab", { name: "Network & Storage" }))
    expect(await screen.findByTestId("k8s-services-table")).toHaveTextContent("198.51.100.30")
    fireEvent.click(screen.getByRole("tab", { name: /HTTPRoutes & TLS/ }))
    expect(await screen.findByTestId("k8s-httproutes-table")).toHaveTextContent("web.example.com")
    fireEvent.click(screen.getByRole("tab", { name: /PVCs/ }))
    expect(await screen.findByTestId("k8s-pvc-usage-bar")).toHaveTextContent("2.5 GiB (25%)")

    fireEvent.click(screen.getByRole("tab", { name: "Events" }))
    expect(await screen.findByTestId("k8s-events-table")).toHaveTextContent("BackOff")
  })

  it("handles null node metrics and validates explicit integer scale input with Argo CD link", async () => {
    const apiFetch = vi.fn(async (path: string, options?: { method?: string }) => {
      if (path === "/plugins/kubernetes/targets") {
        return {
          default_target: "default",
          targets: [{ id: "default", label: "homelab-k3s", status: "healthy", is_default: true }],
        }
      }
      if (path === "/plugins/kubernetes/summary") {
        return {
          cluster_name: "homelab-k3s",
          configured: true,
          read_only: false,
          links: [],
          nodes: [
            {
              name: "node-02",
              ready: true,
              version: "v1.35.5+k3s1",
              roles: ["worker"],
              internal_ip: "198.51.100.11",
              cpu_usage_cores: null,
              cpu_capacity_cores: 4,
              mem_usage_bytes: null,
              mem_capacity_bytes: 8000000000,
            },
          ],
          counts: { namespaces: 1, pods_running: 1, pods_total: 1, deployments: 1, warning_events: 0 },
        }
      }
      if (path === "/plugins/kubernetes/namespaces") {
        return { namespaces: [{ name: "default", phase: "Active", pod_count: 1, actions_allowed: true }] }
      }
      if (path.startsWith("/plugins/kubernetes/workloads")) {
        return {
          workloads: [
            {
              kind: "Deployment",
              namespace: "default",
              name: "worker",
              ready: 1,
              desired: 1,
              status: "healthy",
              images: ["registry.example.com/worker:1.0"],
              gitops_managed: true,
              gitops_app: "worker-app",
              allowed_actions: ["scale"],
              created_at: "2026-11-01T00:00:00Z",
            },
          ],
        }
      }
      if (path === "/plugins/kubernetes/actions/preview" && options?.method === "POST") {
        return {
          token: "example-token-placeholder",
          action_id: "scale",
          target: "Deployment/default/worker",
          risk: "reversible",
          summary: "Scale Deployment/default/worker to 3",
          warnings: [],
          expires_at: "2026-11-27T12:10:00Z",
        }
      }
      throw new Error(`Unexpected path: ${path}`)
    })
    resetTestSdk({ apiFetch })

    const Page = plugin.routes![0].element
    render(<Page pluginId="kubernetes" />)

    const nodesGrid = await screen.findByTestId("k8s-nodes-grid")
    expect(nodesGrid).toHaveTextContent("No metrics")

    fireEvent.click(await screen.findByRole("button", { name: "More actions" }))
    fireEvent.click(screen.getByRole("menuitem", { name: "Scale" }))
    const scaleSheet = await screen.findByTestId("k8s-scale-sheet")
    expect(scaleSheet).toHaveTextContent("Open in Argo CD")
    const scaleInput = await screen.findByLabelText("Target replicas")
    fireEvent.change(scaleInput, { target: { value: "" } })
    fireEvent.click(screen.getByRole("button", { name: "Preview Scale" }))
    expect(await screen.findByRole("alert")).toHaveTextContent("integer between 0 and 100")

    fireEvent.change(scaleInput, { target: { value: "3" } })
    fireEvent.click(screen.getByRole("button", { name: "Preview Scale" }))
    expect(await screen.findByRole("dialog")).toHaveTextContent("Scale Deployment/default/worker to 3")
  })

  it("supports multi-cluster TargetSwitcher, pod crash diagnostics, workload logs, and node maintenance", async () => {
    const calls: Array<{ path: string; method: string; body?: unknown }> = []
    const apiFetch = vi.fn(async (path: string, options?: { method?: string; body?: unknown }) => {
      calls.push({ path, method: options?.method ?? "GET", body: options?.body })
      if (path === "/plugins/kubernetes/targets") {
        return {
          default_target: "prod-eu",
          targets: [
            { id: "prod-eu", label: "Prod EU", status: "healthy", meta: "prod-k3s", is_default: true },
            { id: "staging", label: "Staging", status: "degraded", meta: "staging-k3s", is_default: false },
          ],
        }
      }
      if (path.startsWith("/plugins/kubernetes/summary")) {
        const isStg = path.includes("target=staging")
        return {
          cluster_name: isStg ? "staging-k3s" : "prod-k3s",
          configured: true,
          read_only: false,
          links: [],
          nodes: [
            {
              name: isStg ? "stg-node-01" : "prod-node-01",
              ready: true,
              version: "v1.35.5+k3s1",
              roles: ["worker"],
              internal_ip: "198.51.100.12",
              cpu_usage_cores: 1.0,
              cpu_capacity_cores: 4,
              mem_usage_bytes: 2000000000,
              mem_capacity_bytes: 8000000000,
            },
          ],
          counts: { namespaces: 1, pods_running: 1, pods_total: 1, deployments: 1, warning_events: 1 },
        }
      }
      if (path.startsWith("/plugins/kubernetes/namespaces")) {
        return { namespaces: [{ name: "default", phase: "Active", pod_count: 1, actions_allowed: true }] }
      }
      if (path.startsWith("/plugins/kubernetes/workloads") && !path.includes("/logs")) {
        return {
          workloads: [
            {
              kind: "Deployment",
              namespace: "default",
              name: "api",
              ready: 2,
              desired: 2,
              status: "healthy",
              images: ["registry.example.com/api:2.0"],
              gitops_managed: false,
              gitops_app: null,
              allowed_actions: ["rollout_restart"],
              created_at: "2026-11-01T00:00:00Z",
            },
          ],
        }
      }
      if (path.startsWith("/plugins/kubernetes/workloads/Deployment/default/api/logs?")) {
        return {
          kind: "Deployment",
          namespace: "default",
          name: "api",
          pods: ["api-7d9f8c6b5d-alpha", "api-7d9f8c6b5d-bravo"],
          lines: [
            { pod: "api-7d9f8c6b5d-alpha", source: "alpha", container: "api", line: "ready on 8080" },
            { pod: "api-7d9f8c6b5d-bravo", source: "bravo", container: "api", line: "worker connected" },
          ],
        }
      }
      if (path.startsWith("/plugins/kubernetes/pods/default/crash-pod/diagnostics")) {
        return {
          namespace: "default",
          pod: "crash-pod",
          phase: "Running",
          node_name: "stg-node-01",
          restart_count: 3,
          has_previous_logs: true,
          containers: [
            {
              name: "api",
              ready: false,
              restart_count: 3,
              state: "waiting",
              waiting_reason: "CrashLoopBackOff",
              waiting_message: "back-off restarting",
              last_state: {
                reason: "OOMKilled",
                exit_code: 137,
                signal: 9,
                finished_at: "2026-11-28T10:00:00Z",
                message: "Out of memory",
              },
              has_previous_logs: true,
            },
          ],
          probe_events: [
            {
              namespace: "default",
              type: "Warning",
              reason: "Unhealthy",
              involved_object: "Pod/crash-pod",
              message: "Readiness probe failed",
              count: 4,
              last_seen: "2026-11-28T10:01:00Z",
            },
          ],
          recent_events: [],
        }
      }
      if (path.startsWith("/plugins/kubernetes/pods/default/crash-pod/logs?")) {
        return {
          namespace: "default",
          pod: "crash-pod",
          container: "api",
          lines: ["fatal: out of memory before exit"],
        }
      }
      if (path.startsWith("/plugins/kubernetes/pods")) {
        return {
          pods: [
            {
              namespace: "default",
              name: "crash-pod",
              phase: "Running",
              ready: "0/1",
              restarts: 3,
              waiting_reason: "CrashLoopBackOff",
              last_exit_code: 137,
              last_termination_reason: "OOMKilled",
              has_previous_logs: true,
              node_name: "stg-node-01",
              pod_ip: "198.51.100.40",
              containers: ["api"],
              exec_allowed: true,
              delete_allowed: false,
              created_at: "2026-11-01T00:00:00Z",
            },
          ],
        }
      }
      if (path.startsWith("/plugins/kubernetes/nodes")) {
        return {
          nodes: [
            {
              name: "stg-node-01",
              ready: true,
              unschedulable: true,
              version: "v1.35.5+k3s1",
              roles: ["worker"],
              internal_ip: "198.51.100.12",
              cpu_usage_cores: 1.0,
              cpu_capacity_cores: 4,
              mem_usage_bytes: 2000000000,
              mem_capacity_bytes: 8000000000,
              pod_count: 5,
              taints: ["node.kubernetes.io/unschedulable:NoSchedule"],
              conditions: ["Ready=True"],
              allowed_actions: ["uncordon", "drain"],
            },
          ],
        }
      }
      if (path.startsWith("/plugins/kubernetes/actions/preview") && options?.method === "POST") {
        return {
          token: "example-drain-token-placeholder",
          action_id: "drain",
          target: "Node/stg-node-01",
          risk: "sensitive",
          summary: "drain on Node/stg-node-01",
          warnings: ["Draining cordons the node and evicts all non-DaemonSet, non-mirror pods."],
          expires_at: "2026-11-28T10:10:00Z",
        }
      }
      if (path.startsWith("/plugins/kubernetes/actions/execute") && options?.method === "POST") {
        return {
          audit_id: "aud-drain-1",
          action_id: "drain",
          target: "Node/stg-node-01",
          status: "succeeded",
          message: "drain succeeded on Node/stg-node-01",
          details: { cordoned: true, evicted: ["default/crash-pod"], skipped: [] },
        }
      }
      throw new Error(`Unexpected path: ${path}`)
    })
    resetTestSdk({ apiFetch })

    const Page = plugin.routes![0].element
    render(<Page pluginId="kubernetes" />)

    // TargetSwitcher appears and defaults to prod-eu
    const switcher = await screen.findByTestId("target-switcher")
    const select = switcher.querySelector("select") as HTMLSelectElement
    expect(select.value).toBe("prod-eu")

    // Switch target to staging -> propagates ?target=staging
    fireEvent.change(select, { target: { value: "staging" } })
    await waitFor(() => {
      expect(screen.getByTestId("k8s-counts-bar")).toHaveTextContent("stg-node-01")
    })
    expect(calls.some((c) => c.path === "/plugins/kubernetes/summary?target=staging")).toBe(true)

    // Workload Multi-Pod Aggregated Logs (SSE + Snapshot with [pod-short] source)
    fireEvent.click(await screen.findByRole("button", { name: "Logs" }))
    const wkSheet = await screen.findByTestId("k8s-workload-logs-sheet")
    expect(wkSheet.querySelector("[data-testid='log-viewer']")).toHaveAttribute(
      "data-stream-url",
      "/plugins/kubernetes/workloads/Deployment/default/api/logs/stream?tail_lines=100&max_pods=8&previous=false&target=staging",
    )
    expect(screen.getByTestId("parsed-sse-sample")).toHaveAttribute("data-sample-source", "[alpha]")
    fireEvent.click(wkSheet.querySelectorAll("input[type='checkbox']")[1])
    await waitFor(() => {
      expect(wkSheet).toHaveTextContent("[alpha]")
      expect(wkSheet).toHaveTextContent("ready on 8080")
    })
    fireEvent.click(screen.getByRole("button", { name: "Close" }))

    // Pod Crash & Probe Inspector + --previous crash logs + ?target=staging WS URL
    fireEvent.click(screen.getByRole("tab", { name: "Pods" }))
    const podsTable = await screen.findByTestId("k8s-pods-table")
    expect(podsTable).toHaveTextContent("OOMKilled (137)")
    fireEvent.click(screen.getByRole("button", { name: "More actions" }))
    fireEvent.click(screen.getByRole("menuitem", { name: "Diagnostics" }))
    const diagPanel = await screen.findByTestId("k8s-pod-diagnostics-panel")
    expect(diagPanel).toHaveTextContent("OOMKilled")
    expect(diagPanel).toHaveTextContent("Exit Code: 137")
    expect(diagPanel).toHaveTextContent("Readiness probe failed")

    fireEvent.click(diagPanel.querySelectorAll("button")[0])
    const prevLogViewer = await screen.findByTestId("log-viewer")
    await waitFor(() => {
      expect(prevLogViewer).toHaveTextContent("fatal: out of memory before exit")
    })
    expect(
      calls.some(
        (c) =>
          c.path ===
          "/plugins/kubernetes/pods/default/crash-pod/logs?container=api&tail_lines=200&previous=true&target=staging",
      ),
    ).toBe(true)

    fireEvent.click(screen.getByRole("tab", { name: "Terminal" }))
    expect(await screen.findByTestId("terminal-pane")).toHaveAttribute(
      "data-ws-url",
      "ws://127.0.0.1/api/v1/plugins/kubernetes/ws/pods/default/crash-pod/exec?container=api&shell=%2Fbin%2Fsh&target=staging",
    )
    fireEvent.click(screen.getByRole("button", { name: "Close" }))

    // Nodes tab + 2-step Drain action
    fireEvent.click(screen.getByRole("tab", { name: "Nodes" }))
    const nodesTable = await screen.findByTestId("k8s-nodes-table")
    expect(nodesTable).toHaveTextContent("Cordoned")
    expect(nodesTable).toHaveTextContent("node.kubernetes.io/unschedulable:NoSchedule")

    fireEvent.click(screen.getByRole("button", { name: "More actions" }))
    fireEvent.click(screen.getByRole("menuitem", { name: "Drain" }))
    const dialog = await screen.findByRole("dialog")
    expect(dialog).toHaveTextContent("drain on Node/stg-node-01")
    fireEvent.click(screen.getByRole("button", { name: "Execute" }))
    expect(await screen.findByRole("status")).toHaveTextContent("aud-drain-1")
    expect(calls.some((c) => c.path === "/plugins/kubernetes/actions/execute?target=staging")).toBe(
      true,
    )
  })

  it("renders ZH localization cleanly", async () => {
    const apiFetch = vi.fn(async (path: string) => {
      if (path === "/plugins/kubernetes/targets") {
        return { default_target: "default", targets: [{ id: "default", label: "default", status: "healthy", is_default: true }] }
      }
      if (path === "/plugins/kubernetes/summary") {
        return {
          cluster_name: "zh-k3s",
          configured: false,
          read_only: true,
          links: [],
          nodes: [],
          counts: { namespaces: 0, pods_running: 0, pods_total: 0, deployments: 0, warning_events: 0 },
        }
      }
      throw new Error(`Unexpected path: ${path}`)
    })
    resetTestSdk({ locale: "zh", apiFetch })

    const Page = plugin.routes![0].element
    render(<Page pluginId="kubernetes" />)
    expect(await screen.findByTestId("empty-state")).toHaveTextContent("Kubernetes 未配置")
  })

  it("supports Wave B priority sort, filter pills, shared PVCs, terminated pod diagnostics/snapshots, event sheet, and URL deep-links", async () => {
    const requestedPaths: string[] = []
    const apiFetch = vi.fn(async (path: string) => {
      requestedPaths.push(path)
      if (path === "/plugins/kubernetes/targets") {
        return {
          default_target: "default",
          targets: [{ id: "default", label: "homelab-k3s", status: "healthy", is_default: true }],
        }
      }
      if (path === "/plugins/kubernetes/summary") {
        return {
          cluster_name: "homelab-k3s",
          configured: true,
          read_only: true,
          links: [],
          nodes: [
            {
              name: "node-01",
              ready: true,
              version: "v1.35.5+k3s1",
              roles: ["control-plane"],
              internal_ip: "198.51.100.10",
              cpu_usage_cores: 0.88,
              cpu_capacity_cores: 8,
              mem_usage_bytes: 12000000000,
              mem_capacity_bytes: 16000000000,
            },
          ],
          counts: {
            namespaces: 3,
            pods_running: 10,
            pods_total: 14,
            pods_succeeded: 2,
            pods_failed: 2,
            pods_pending: 0,
            pods_unhealthy: 2,
            deployments: 4,
            warning_events: 3,
          },
        }
      }
      if (path === "/plugins/kubernetes/namespaces") {
        return {
          namespaces: [
            { name: "default", phase: "Active", pod_count: 5, actions_allowed: false },
            { name: "jobs", phase: "Active", pod_count: 3, actions_allowed: false },
          ],
        }
      }
      if (path.startsWith("/plugins/kubernetes/workloads")) {
        return {
          workloads: [
            {
              kind: "Deployment",
              namespace: "alpha",
              name: "aaa-healthy",
              ready: 1,
              desired: 1,
              status: "healthy",
              images: ["registry.example.com/a:1.0", "registry.example.com/sidecar:1.0"],
              gitops_managed: false,
              gitops_app: null,
              allowed_actions: [],
              created_at: "2026-11-01T00:00:00Z",
            },
            {
              kind: "Job",
              namespace: "alpha",
              name: "bbb-done-job",
              ready: 1,
              desired: 1,
              status: "healthy",
              images: ["registry.example.com/job:1.0"],
              gitops_managed: false,
              gitops_app: null,
              allowed_actions: [],
              created_at: "2026-11-01T00:00:00Z",
            },
            {
              kind: "Job",
              namespace: "jobs",
              name: "zzz-failed-job",
              ready: 0,
              desired: 1,
              status: "degraded",
              images: ["registry.example.com/job:2.0"],
              gitops_managed: false,
              gitops_app: null,
              allowed_actions: [],
              created_at: "2026-11-01T00:00:00Z",
            },
          ],
        }
      }
      if (path.startsWith("/plugins/kubernetes/pods/jobs/job-fail-1/diagnostics")) {
        return {
          namespace: "jobs",
          pod: "job-fail-1",
          phase: "Failed",
          node_name: "node-01",
          restart_count: 0,
          has_previous_logs: false,
          containers: [
            {
              name: "runner",
              ready: false,
              restart_count: 0,
              state: "terminated",
              waiting_reason: null,
              waiting_message: null,
              terminated_state: {
                reason: "Error",
                exit_code: 2,
                signal: null,
                finished_at: "2026-11-29T08:00:00Z",
                message: "db migration failed",
              },
              last_state: {
                reason: "Error",
                exit_code: 2,
                signal: null,
                finished_at: "2026-11-29T08:00:00Z",
                message: "db migration failed",
              },
              has_previous_logs: false,
            },
          ],
          probe_events: [],
          recent_events: [],
        }
      }
      if (path.startsWith("/plugins/kubernetes/pods/jobs/job-fail-1/logs?")) {
        return {
          namespace: "jobs",
          pod: "job-fail-1",
          container: "runner",
          lines: ["error: migration failed at step 3"],
        }
      }
      if (path.startsWith("/plugins/kubernetes/pods")) {
        return {
          pods: [
            {
              namespace: "alpha",
              name: "aaa-running",
              phase: "Running",
              ready: "1/1",
              restarts: 1,
              last_exit_code: 0,
              last_termination_reason: "Completed",
              has_previous_logs: true,
              node_name: "node-01",
              pod_ip: "198.51.100.21",
              containers: ["app"],
              exec_allowed: false,
              delete_allowed: false,
              created_at: "2026-11-01T00:00:00Z",
            },
            {
              namespace: "alpha",
              name: "bbb-succeeded",
              phase: "Succeeded",
              ready: "0/1",
              restarts: 0,
              last_exit_code: 0,
              last_termination_reason: "Completed",
              has_previous_logs: false,
              node_name: "node-01",
              pod_ip: null,
              containers: ["job"],
              exec_allowed: false,
              delete_allowed: false,
              created_at: "2026-11-01T00:00:00Z",
            },
            {
              namespace: "jobs",
              name: "job-fail-1",
              phase: "Failed",
              ready: "0/1",
              restarts: 0,
              last_exit_code: 2,
              last_termination_reason: "Error",
              has_previous_logs: false,
              node_name: "node-01",
              pod_ip: "198.51.100.22",
              containers: ["runner"],
              exec_allowed: false,
              delete_allowed: false,
              created_at: "2026-11-01T00:00:00Z",
            },
          ],
        }
      }
      if (path.startsWith("/plugins/kubernetes/network")) {
        return {
          gateway_api_available: true,
          cert_manager_available: true,
          services: [{ namespace: "default", name: "web", type: "ClusterIP", cluster_ip: "198.51.100.30", ports: ["80/TCP"] }],
          http_routes: [{ namespace: "default", name: "web", hostnames: ["web.example.com"], gateways: ["gw/main"], accepted: true, backend_refs: ["web"] }],
          certificates: [{ namespace: "default", name: "tls", ready: true, not_after: "2027-02-01T00:00:00Z" }],
        }
      }
      if (path.startsWith("/plugins/kubernetes/storage")) {
        return {
          pvcs: [
            {
              namespace: "default",
              name: "app-data",
              phase: "Bound",
              capacity: "2Gi",
              storage_class: "local-path",
              capacity_bytes: 315 * 1024 ** 3,
              used_bytes: 202 * 1024 ** 3,
              used_percent: 64.13,
              shared_fs: true,
              requested_bytes: 2 * 1024 ** 3,
              fs_capacity_bytes: 315 * 1024 ** 3,
            },
          ],
        }
      }
      if (path.startsWith("/plugins/kubernetes/events")) {
        return {
          events: [
            {
              namespace: "alpha",
              type: "Warning",
              reason: "OldWarning",
              involved_object: "Pod/aaa",
              message: "older message",
              count: 1,
              last_seen: "2026-11-29T07:00:00Z",
            },
            {
              namespace: "jobs",
              type: "Warning",
              reason: "BackoffLimitExceeded",
              involved_object: "Pod/job-fail-1",
              message: "Full untruncated failure message from Kubernetes controller",
              count: 4,
              last_seen: "2026-11-29T09:00:00Z",
            },
          ],
        }
      }
      throw new Error(`Unexpected path: ${path}`)
    })
    resetTestSdk({ locale: "zh", apiFetch })

    const Page = plugin.routes![0].element
    render(
      <MemoryRouter initialEntries={["/p/kubernetes"]}>
        <Page pluginId="kubernetes" />
      </MemoryRouter>,
    )

    // Summary hero labels & failed pod count surfaced
    const countsBar = await screen.findByTestId("k8s-counts-bar")
    expect(countsBar).toHaveTextContent("CPU 11% · 内存 75%")
    expect(countsBar).toHaveTextContent("2 失败")

    // Workloads priority sorted (degraded zzz-failed-job first) + +1 image badge + filter pills
    const wkTable = await screen.findByTestId("k8s-workloads-table")
    const wkRows = wkTable.querySelectorAll("tbody tr")
    expect(wkRows[0]).toHaveTextContent("zzz-failed-job")
    expect(wkTable).toHaveTextContent("+1")

    fireEvent.click(screen.getByRole("button", { name: /隐藏已完成 Job/ }))
    expect(wkTable).not.toHaveTextContent("bbb-done-job")
    expect(wkTable).toHaveTextContent("zzz-failed-job")

    fireEvent.click(screen.getByRole("button", { name: /仅看异常/ }))
    expect(wkTable).not.toHaveTextContent("aaa-healthy")
    expect(wkTable).toHaveTextContent("zzz-failed-job")

    // Pods priority sort, neutral Completed (0), danger Error (2), snapshot logs & state.terminated diagnostics
    fireEvent.click(screen.getByRole("tab", { name: "Pods" }))
    const podsTable = await screen.findByTestId("k8s-pods-table")
    const podRows = podsTable.querySelectorAll("tbody tr")
    expect(podRows[0]).toHaveTextContent("job-fail-1")

    const completedBadge = screen.getAllByText("Completed (0)")[0]
    expect(completedBadge).toHaveAttribute("data-tone", "neutral")
    const failedBadge = screen.getByText("Error (2)")
    expect(failedBadge).toHaveAttribute("data-tone", "danger")

    // Clicking Failed pod opens snapshot logs (NOT SSE stream)
    fireEvent.click(podRows[0])
    const podLogViewer = await screen.findByTestId("log-viewer")
    expect(podLogViewer).toHaveAttribute("data-stream-url", "")
    await waitFor(() => {
      expect(podLogViewer).toHaveTextContent("error: migration failed at step 3")
    })
    expect(requestedPaths.some((p) => p.includes("/logs/stream"))).toBe(false)

    // Diagnostics shows state.terminated details and localized "已终止", without bogus previous-logs button
    fireEvent.click(screen.getByRole("tab", { name: "崩溃与探针" }))
    const diagPanel = await screen.findByTestId("k8s-pod-diagnostics-panel")
    expect(diagPanel).toHaveTextContent("已终止")
    expect(diagPanel).toHaveTextContent("退出码: 2")
    expect(diagPanel).toHaveTextContent("db migration failed")
    expect(diagPanel).not.toHaveTextContent("查看崩溃前日志")
    fireEvent.click(screen.getByRole("button", { name: "Close" }))

    // Network & Storage sub-tabs + localized ZH HTTPRoute/PVC + Shared-FS PVC display
    fireEvent.click(screen.getByRole("tab", { name: "网络与存储" }))
    fireEvent.click(screen.getByRole("tab", { name: /HTTPRoutes & TLS/ }))
    expect(await screen.findByTestId("k8s-httproutes-table")).toHaveTextContent("已接受")
    fireEvent.click(screen.getByRole("tab", { name: /PVCs/ }))
    const pvcsTable = await screen.findByTestId("k8s-pvcs-table")
    expect(pvcsTable).toHaveTextContent("已绑定")
    expect(pvcsTable).toHaveTextContent("声明 2Gi")
    expect(screen.getByTestId("k8s-pvc-usage-bar")).toHaveTextContent("节点池 64% (202.0 GiB / 315.0 GiB)")

    // Click Warning Events StatTile -> jumps to Events tab with Warning filter + newest-first + EventDetailSheet
    fireEvent.click(screen.getByTestId("k8s-warnings-tile"))
    const eventsTable = await screen.findByTestId("k8s-events-table")
    await waitFor(() => {
      expect(eventsTable.querySelectorAll("tbody tr")[0]).toHaveTextContent("BackoffLimitExceeded")
    })
    expect(requestedPaths.some((p) => p.includes("/plugins/kubernetes/events") && p.includes("type=Warning"))).toBe(true)

    fireEvent.click(eventsTable.querySelectorAll("tbody tr")[0])
    const eventSheet = await screen.findByTestId("k8s-event-detail-sheet")
    expect(eventSheet).toHaveTextContent("Full untruncated failure message from Kubernetes controller")
    fireEvent.click(screen.getByRole("button", { name: "Close" }))
  })

  it("honors URL query params (?tab=&ns=&q=&pod=) and formats YAML cleanly", async () => {
    expect(
      formatManifestYaml({
        apiVersion: "v1",
        kind: "ConfigMap",
        metadata: { name: "cfg", labels: { "app.kubernetes.io/part-of": "web" } },
        data: { "flag": "true", multiline: "line1\nline2" },
      }),
    ).toContain("flag: 'true'")

    const apiFetch = vi.fn(async (path: string) => {
      if (path === "/plugins/kubernetes/targets") {
        return { default_target: "default", targets: [{ id: "default", label: "default", status: "healthy", is_default: true }] }
      }
      if (path === "/plugins/kubernetes/summary") {
        return {
          cluster_name: "homelab-k3s",
          configured: true,
          read_only: true,
          links: [],
          nodes: [],
          counts: { namespaces: 1, pods_running: 0, pods_total: 1, pods_failed: 1, deployments: 0, warning_events: 0 },
        }
      }
      if (path === "/plugins/kubernetes/namespaces") {
        return { namespaces: [{ name: "jobs", phase: "Active", pod_count: 1, actions_allowed: false }] }
      }
      if (path.startsWith("/plugins/kubernetes/pods/jobs/failed-job-1/logs?")) {
        return { namespace: "jobs", pod: "failed-job-1", container: "worker", lines: ["boom"] }
      }
      if (path.startsWith("/plugins/kubernetes/pods")) {
        return {
          pods: [
            {
              namespace: "jobs",
              name: "failed-job-1",
              phase: "Failed",
              ready: "0/1",
              restarts: 0,
              node_name: "node-01",
              pod_ip: null,
              containers: ["worker"],
              exec_allowed: false,
              delete_allowed: false,
              created_at: "2026-11-01T00:00:00Z",
            },
          ],
        }
      }
      throw new Error(`Unexpected path: ${path}`)
    })
    resetTestSdk({ locale: "en", apiFetch })

    const Page = plugin.routes![0].element
    render(
      <MemoryRouter initialEntries={["/p/kubernetes?tab=pods&ns=jobs&q=failed-job&pod=failed-job-1"]}>
        <Page pluginId="kubernetes" />
      </MemoryRouter>,
    )

    const inspectSheet = await screen.findByTestId("k8s-pod-inspect-sheet")
    expect(inspectSheet).toHaveTextContent("jobs/failed-job-1")
    expect(screen.getByPlaceholderText("Search pods, nodes, IPs...")).toHaveValue("failed-job")
    const deepLogViewer = await screen.findByTestId("log-viewer")
    await waitFor(() => {
      expect(deepLogViewer).toHaveTextContent("boom")
    })
  })
})
