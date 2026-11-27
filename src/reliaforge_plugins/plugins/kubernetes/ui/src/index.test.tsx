import { fireEvent, render, screen } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import plugin from "./index"
import { resetTestSdk } from "./test/setup"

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
          pvcs: [{ namespace: "default", name: "data", phase: "Bound", capacity: "10Gi", storage_class: "local-path" }],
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

    const workloadsTable = await screen.findByTestId("k8s-workloads-table")
    expect(workloadsTable).toHaveTextContent("web-app")
    expect(workloadsTable).not.toHaveTextContent("Argo CD: web-app")

    fireEvent.click(screen.getByRole("button", { name: "Manifest" }))
    const manifestSheet = await screen.findByTestId("k8s-manifest-drawer")
    expect(manifestSheet).toHaveTextContent("managedFields hidden")
    expect(manifestSheet).toHaveTextContent("Redacted sensitive fields: data.tls.key")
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
    expect(await screen.findByTestId("k8s-httproutes-table")).toHaveTextContent("web.example.com")

    fireEvent.click(screen.getByRole("tab", { name: "Events" }))
    expect(await screen.findByTestId("k8s-events-table")).toHaveTextContent("BackOff")
  })

  it("handles null node metrics and validates explicit integer scale input", async () => {
    const apiFetch = vi.fn(async (path: string, options?: { method?: string }) => {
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
              gitops_managed: false,
              gitops_app: null,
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
    const scaleInput = await screen.findByLabelText("Target replicas")
    fireEvent.change(scaleInput, { target: { value: "" } })
    fireEvent.click(screen.getByRole("button", { name: "Preview Scale" }))
    expect(await screen.findByRole("alert")).toHaveTextContent("integer between 0 and 100")

    fireEvent.change(scaleInput, { target: { value: "3" } })
    fireEvent.click(screen.getByRole("button", { name: "Preview Scale" }))
    expect(await screen.findByRole("dialog")).toHaveTextContent("Scale Deployment/default/worker to 3")
  })
})
