import { fireEvent, render, screen, within } from "@testing-library/react"
import { MemoryRouter, useLocation } from "react-router-dom"
import { beforeEach, describe, expect, it, vi } from "vitest"
import plugin from "./index"
import { resetTestSdk } from "./test/setup"

function LocationProbe() {
  const location = useLocation()
  return <div data-testid="test-location">{`${location.pathname}${location.search}`}</div>
}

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

  it("renders header meta summary with deviation badge, Sheet resource tree, pre-Sync diff review, and RowActions sync for OutOfSync apps", async () => {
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
          auto_sync: true,
          rollback_blocked_reason:
            "Rollback is blocked while automated sync or self-heal is enabled; disable auto-sync or revert in Git.",
          history: [
            {
              id: 2,
              revision: "abc1234def",
              deployed_at: "2026-11-27T11:00:00Z",
              deploy_started_at: null,
              source_repo: "https://github.com/example/platform.git",
              initiated_by: "alice@example.com",
            },
            {
              id: 1,
              revision: "999888777",
              deployed_at: "2026-11-26T11:00:00Z",
              deploy_started_at: null,
              source_repo: "https://github.com/example/platform.git",
              initiated_by: "bob@example.com",
            },
          ],
          resources: [
            { kind: "Deployment", namespace: "monitoring", name: "prometheus", status: "OutOfSync", health: "Healthy" },
          ],
        }
      }
      if (path === "/plugins/gitops_argocd/applications/monitoring/diff") {
        return {
          name: "monitoring",
          has_diff: true,
          total_resources: 2,
          changed_resources: 2,
          diffs: [
            {
              kind: "Deployment",
              group: "apps",
              namespace: "monitoring",
              name: "prometheus",
              status: "OutOfSync",
              unified_diff: "--- live\n+++ desired\n@@ -1 +1 @@\n-replicas: 1\n+replicas: 2",
              redacted: false,
            },
            {
              kind: "Secret",
              group: "",
              namespace: "monitoring",
              name: "prom-creds",
              status: "OutOfSync",
              unified_diff: "--- live\n+++ desired\n@@ -1 +1 @@\n-password: <redacted (live)>\n+password: <redacted (desired)>",
              redacted: true,
            },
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

    // Switch to Manifest Diff tab inside Detail Sheet
    fireEvent.click(screen.getByTestId("argocd-tab-diff"))
    expect(await screen.findByTestId("argocd-diff-panel")).toHaveTextContent("replicas: 2")
    expect(screen.getByTestId("argocd-diff-redacted-badge")).toHaveTextContent("Redacted Secret")

    // Switch to Sync History tab -> blocked warning banner & disabled rollback buttons
    fireEvent.click(screen.getByTestId("argocd-tab-history"))
    expect(await screen.findByTestId("argocd-rollback-blocked-banner")).toHaveTextContent("automated sync or self-heal")
    expect(screen.getByTestId("argocd-rollback-btn-1")).toBeDisabled()

    fireEvent.click(screen.getByRole("button", { name: "Close" }))

    // Sync opens pre-Sync review Sheet first, then proceeds to ConfirmActionDialog
    fireEvent.click(screen.getByRole("button", { name: "Sync" }))
    const preSyncSheet = await screen.findByTestId("argocd-presync-sheet")
    expect(preSyncSheet).toHaveTextContent("replicas: 2")
    expect(preSyncSheet).toHaveTextContent("Redacted Secret")
    fireEvent.click(screen.getByTestId("argocd-presync-proceed"))

    expect(await screen.findByRole("dialog")).toHaveTextContent("Sync Argo CD application monitoring")

    fireEvent.click(screen.getByText("Execute"))
    expect(await screen.findByTestId("argocd-action-notice")).toHaveTextContent("aud-0002")
  })

  it("moves Sync into More menu when already Synced, shows clean empty diff, and closes dialog on blocked execute", async () => {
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
      if (path === "/plugins/gitops_argocd/applications/core/diff") {
        return {
          name: "core",
          has_diff: false,
          total_resources: 2,
          changed_resources: 0,
          diffs: [],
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

    const preSyncSheet = await screen.findByTestId("argocd-presync-sheet")
    expect(await screen.findByTestId("empty-state")).toHaveTextContent("No manifest drift detected")
    expect(screen.getByTestId("argocd-presync-nodrift-notice")).toHaveTextContent("force a re-sync")
    expect(screen.getByTestId("argocd-presync-proceed")).toHaveAttribute("variant", "secondary")
    expect(preSyncSheet).toBeInTheDocument()
    fireEvent.click(screen.getByTestId("argocd-presync-proceed"))

    expect(await screen.findByRole("dialog")).toHaveTextContent("Sync core")

    fireEvent.click(screen.getByText("Execute"))
    const alert = await screen.findByRole("alert")
    expect(alert).toHaveTextContent("Blocked by policy")
    expect(alert).toHaveTextContent("aud-0009")
    expect(screen.queryByRole("dialog")).toBeNull()
  })

  it("supports guarded 2-step rollback from Sync History for manual-sync applications", async () => {
    const apiFetch = vi.fn(async (path: string, options?: { method?: string; body?: unknown }) => {
      if (path === "/plugins/gitops_argocd/applications") {
        return {
          configured: true,
          read_only: false,
          argocd_web_url: "https://argo.example.com",
          applications: [
            {
              name: "payments",
              project: "core",
              namespace: "payments",
              sync_status: "OutOfSync",
              health_status: "Healthy",
              revision: "rev33333",
              self_heal: false,
              prune: false,
              out_of_sync_count: 1,
              web_url: "",
              allowed_actions: ["refresh", "hard_refresh", "sync", "rollback"],
            },
          ],
        }
      }
      if (path === "/plugins/gitops_argocd/applications/payments") {
        return {
          name: "payments",
          project: "core",
          namespace: "payments",
          sync_status: "OutOfSync",
          health_status: "Healthy",
          revision: "rev33333",
          self_heal: false,
          prune: false,
          out_of_sync_count: 1,
          web_url: "",
          allowed_actions: ["refresh", "hard_refresh", "sync", "rollback"],
          auto_sync: false,
          rollback_blocked_reason: null,
          resources: [],
          history: [
            {
              id: 3,
              revision: "rev33333",
              deployed_at: "2026-11-28T03:00:00Z",
              deploy_started_at: null,
              source_repo: "https://github.com/example/payments.git",
              initiated_by: "alice@example.com",
            },
            {
              id: 2,
              revision: "rev22222",
              deployed_at: "2026-11-27T02:00:00Z",
              deploy_started_at: null,
              source_repo: "https://github.com/example/payments.git",
              initiated_by: "bob@example.com",
            },
          ],
        }
      }
      if (path === "/plugins/gitops_argocd/applications/payments/actions/preview" && options?.method === "POST") {
        expect(options.body).toEqual({ action: "rollback", revision_id: 2 })
        return {
          token: "example-rollback-token",
          action_id: "rollback",
          target: "payments",
          risk: "sensitive",
          summary: "Rollback Argo CD application 'payments' to revision 2",
          warnings: ["Rollback reverts 'payments' to history ID 2 with prune=false."],
          expires_at: "2026-11-28T04:00:00Z",
        }
      }
      if (path === "/plugins/gitops_argocd/applications/payments/actions/execute" && options?.method === "POST") {
        expect(options.body).toEqual({ token: "example-rollback-token" })
        return {
          audit_id: "aud-0042",
          action_id: "rollback",
          target: "payments",
          status: "succeeded",
          message: "Argo CD rollback to revision 2 submitted for payments",
          details: { prune: false, revision_id: 2 },
        }
      }
      throw new Error(`Unexpected call: ${path}`)
    })
    resetTestSdk({ apiFetch })

    const Page = plugin.routes![0].element
    render(<Page pluginId="gitops_argocd" />)

    expect(await screen.findByTestId("argocd-apps-table")).toHaveTextContent("payments")
    fireEvent.click(screen.getByRole("button", { name: "Resource Tree" }))
    expect(await screen.findByTestId("argocd-tree-drawer")).toBeInTheDocument()

    fireEvent.click(screen.getByTestId("argocd-tab-history"))
    expect(await screen.findByTestId("argocd-history-table")).toHaveTextContent("rev22222")
    expect(screen.queryByTestId("argocd-rollback-blocked-banner")).toBeNull()
    expect(screen.getByTestId("argocd-rollback-btn-3")).toBeDisabled()
    expect(screen.getByTestId("argocd-rollback-btn-2")).toBeEnabled()

    fireEvent.click(screen.getByTestId("argocd-rollback-btn-2"))
    const dialog = await screen.findByTestId("confirm-action-dialog")
    expect(dialog).toHaveTextContent("Rollback Argo CD application 'payments' to revision 2")
    expect(screen.getByTestId("confirm-warning-banner")).toHaveTextContent("prune=false")

    fireEvent.click(screen.getByText("Execute"))
    expect(await screen.findByTestId("argocd-action-notice")).toHaveTextContent("aud-0042")
  })

  it("renders Chinese locale for inventory, diff, history, and blocked rollback", async () => {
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
      if (path === "/plugins/gitops_argocd/applications/ingress") {
        return {
          name: "ingress",
          project: "infra",
          namespace: "kube-system",
          sync_status: "OutOfSync",
          health_status: "Degraded",
          revision: "12345678abcd",
          self_heal: true,
          prune: true,
          out_of_sync_count: 2,
          web_url: "",
          allowed_actions: [],
          auto_sync: true,
          rollback_blocked_reason:
            "Rollback is blocked while automated sync or self-heal is enabled; disable auto-sync or revert in Git.",
          resources: [],
          history: [
            {
              id: 2,
              revision: "12345678abcd",
              deployed_at: "2026-11-28T01:00:00Z",
              deploy_started_at: null,
              source_repo: "https://github.com/example/infra.git",
              initiated_by: "automated",
            },
          ],
        }
      }
      if (path === "/plugins/gitops_argocd/applications/ingress/diff") {
        return {
          name: "ingress",
          has_diff: false,
          total_resources: 1,
          changed_resources: 0,
          diffs: [],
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

    fireEvent.click(screen.getByRole("button", { name: "资源树" }))
    expect(await screen.findByTestId("argocd-tab-diff")).toHaveTextContent("清单差异")
    fireEvent.click(screen.getByTestId("argocd-tab-diff"))
    expect(await screen.findByTestId("empty-state")).toHaveTextContent("未检测到清单漂移")

    fireEvent.click(screen.getByTestId("argocd-tab-history"))
    const blockedBanner = await screen.findByTestId("argocd-rollback-blocked-banner")
    expect(blockedBanner).toHaveTextContent("启用自动同步或自动修复时已禁止回滚")
    expect(blockedBanner).not.toHaveTextContent("Rollback is blocked")
    const historyTable = screen.getByTestId("argocd-history-table")
    expect(historyTable).toHaveTextContent("自动触发")
    const historyCommitLink = screen.getByTestId("argocd-history-commit-link-2")
    expect(historyCommitLink).toHaveTextContent("12345678")
    expect(historyCommitLink).not.toHaveTextContent("12345678abcd")
    expect(historyCommitLink).toHaveAttribute(
      "href",
      "https://github.com/example/infra/commit/12345678abcd",
    )
    expect(historyCommitLink).toHaveAttribute("target", "_blank")
    expect(historyCommitLink).toHaveAttribute("rel", "noopener noreferrer")
  })

  it("prioritizes unhealthy and out-of-sync apps, supports filter pills + clickable header badge, mobile dual status, and symmetrical policy badges", async () => {
    const apiFetch = vi.fn(async (path: string) => {
      if (path === "/plugins/gitops_argocd/applications") {
        return {
          configured: true,
          read_only: true,
          argocd_web_url: "https://argo.example.com",
          applications: [
            {
              name: "alpha-healthy",
              project: "core",
              namespace: "alpha",
              sync_status: "Synced",
              health_status: "Healthy",
              revision: "aaaa1111bbbb2222",
              repo_url: "https://git.example.com/org/repo.git",
              self_heal: true,
              prune: true,
              out_of_sync_count: 0,
              web_url: "",
              allowed_actions: [],
            },
            {
              name: "zeta-drift",
              project: "core",
              namespace: "zeta",
              sync_status: "OutOfSync",
              health_status: "Healthy",
              revision: "bbbb2222cccc3333",
              repo_url: "ssh://git@example.com/org/repo.git",
              self_heal: false,
              prune: false,
              out_of_sync_count: 1,
              web_url: "",
              allowed_actions: [],
            },
            {
              name: "middle-degraded",
              project: "apps",
              namespace: "middle",
              sync_status: "Synced",
              health_status: "Degraded",
              revision: "cccc3333dddd4444",
              repo_url: "https://git.example.com/org/repo",
              self_heal: true,
              prune: false,
              out_of_sync_count: 0,
              web_url: "",
              allowed_actions: [],
            },
            {
              name: "beta-missing",
              project: "apps",
              namespace: "beta",
              sync_status: "Synced",
              health_status: "Missing",
              revision: "dddd4444eeee5555",
              repo_url: "",
              self_heal: false,
              prune: true,
              out_of_sync_count: 0,
              web_url: "",
              allowed_actions: [],
            },
          ],
        }
      }
      throw new Error(`Unexpected call: ${path}`)
    })
    resetTestSdk({ locale: "en", apiFetch })

    const Page = plugin.routes![0].element
    render(
      <MemoryRouter initialEntries={["/"]}>
        <Page pluginId="gitops_argocd" />
      </MemoryRouter>,
    )

    const table = await screen.findByTestId("argocd-apps-table")
    const rows = Array.from(table.querySelectorAll("tbody tr"))
    expect(rows.map((tr) => tr.querySelector("td")?.textContent?.trim())).toEqual([
      "middle-degraded",
      "beta-missing",
      "zeta-drift",
      "alpha-healthy",
    ])

    // Mobile dual status renders health inside sync_status cell so Synced/Degraded is visible on < sm
    expect(screen.getByTestId("argocd-mobile-health-middle-degraded")).toHaveTextContent("Degraded")

    // Symmetrical Policy badges for self_heal and prune
    const alphaRow = rows[3]
    const policyBadges = Array.from(alphaRow.querySelectorAll('[data-tone="neutral"]')).map((el) =>
      el.textContent?.trim(),
    )
    expect(policyBadges).toEqual(["Self-Heal", "Prune"])

    // Row commit SHA is 8 chars and links HTTP(S) repo without .git, not ssh://
    const alphaCommit = screen.getByTestId("argocd-row-commit-link-alpha-healthy")
    expect(alphaCommit).toHaveTextContent("aaaa1111")
    expect(alphaCommit).toHaveAttribute(
      "href",
      "https://git.example.com/org/repo/commit/aaaa1111bbbb2222",
    )
    expect(screen.queryByTestId("argocd-row-commit-link-zeta-drift")).toBeNull()

    // Clickable header "2 Attention" badge activates Needs Attention filter
    fireEvent.click(screen.getByTestId("argocd-attention-filter-btn"))
    expect(screen.getByTestId("argocd-filter-attention")).toHaveAttribute("aria-pressed", "true")
    const attentionRows = Array.from(
      screen.getByTestId("argocd-apps-table").querySelectorAll("tbody tr"),
    )
    expect(attentionRows.map((tr) => tr.querySelector("td")?.textContent?.trim())).toEqual([
      "middle-degraded",
      "beta-missing",
      "zeta-drift",
    ])

    // Out of Sync filter pill
    fireEvent.click(screen.getByTestId("argocd-filter-out_of_sync"))
    const driftRows = Array.from(
      screen.getByTestId("argocd-apps-table").querySelectorAll("tbody tr"),
    )
    expect(driftRows.map((tr) => tr.querySelector("td")?.textContent?.trim())).toEqual([
      "zeta-drift",
    ])

    // Reset to All
    fireEvent.click(screen.getByTestId("argocd-filter-all"))
    expect(screen.getByTestId("argocd-apps-table").querySelectorAll("tbody tr")).toHaveLength(4)
  })

  it("opens ?app= deep-link drawer, renders indented resource tree, health messages, neutral stateless health, K8s jumps, underline tabs, and clears ?app= on close", async () => {
    const apiFetch = vi.fn(async (path: string) => {
      if (path === "/plugins/gitops_argocd/applications") {
        return {
          configured: true,
          read_only: true,
          argocd_web_url: "https://argo.example.com",
          applications: [
            {
              name: "webshop-api",
              project: "apps",
              namespace: "webshop-api",
              sync_status: "Synced",
              health_status: "Degraded",
              revision: "9bd64a1c12345678",
              repo_url: "https://git.example.com/team/homelab-gitops.git",
              self_heal: true,
              prune: false,
              out_of_sync_count: 0,
              web_url: "",
              allowed_actions: [],
            },
          ],
        }
      }
      if (path === "/plugins/gitops_argocd/applications/webshop-api") {
        return {
          name: "webshop-api",
          project: "apps",
          namespace: "webshop-api",
          sync_status: "Synced",
          health_status: "Degraded",
          revision: "9bd64a1c12345678",
          repo_url: "https://git.example.com/team/homelab-gitops.git",
          self_heal: true,
          prune: false,
          out_of_sync_count: 0,
          web_url: "",
          allowed_actions: [],
          auto_sync: true,
          rollback_blocked_reason:
            "Rollback is blocked while automated sync or self-heal is enabled; disable auto-sync or revert in Git.",
          resources: [
            {
              kind: "CronJob",
              namespace: "webshop-api",
              name: "webshop-cron",
              status: "Synced",
              health: "Degraded",
              health_message: "Latest scheduled job failed",
              uid: "uid-cron",
              parent_refs: [],
              depth: 0,
            },
            {
              kind: "Job",
              namespace: "webshop-api",
              name: "webshop-cron-fail",
              status: "",
              health: "Degraded",
              health_message: "Job has reached the specified backoff limit",
              uid: "uid-job",
              parent_refs: ["uid-cron"],
              depth: 1,
            },
            {
              kind: "Pod",
              namespace: "webshop-api",
              name: "webshop-cron-fail-pod",
              status: "",
              health: "Degraded",
              health_message: "Back-off restarting failed container",
              uid: "uid-pod",
              parent_refs: ["uid-job"],
              depth: 2,
            },
            {
              kind: "Service",
              namespace: "webshop-api",
              name: "webshop-svc",
              status: "Synced",
              health: "Healthy",
              uid: "uid-svc",
              parent_refs: [],
              depth: 0,
            },
            {
              kind: "HTTPRoute",
              namespace: "webshop-api",
              name: "webshop-route",
              status: "Synced",
              health: "Healthy",
              uid: "uid-route",
              parent_refs: [],
              depth: 0,
            },
            {
              kind: "PersistentVolumeClaim",
              namespace: "webshop-api",
              name: "webshop-data",
              status: "Synced",
              health: "Healthy",
              uid: "uid-pvc",
              parent_refs: [],
              depth: 0,
            },
            {
              kind: "Namespace",
              namespace: "",
              name: "webshop-api",
              status: "Synced",
              health: "",
              uid: "uid-ns",
              parent_refs: [],
              depth: 0,
            },
            {
              kind: "NetworkPolicy",
              namespace: "webshop-api",
              name: "default-deny",
              status: "Synced",
              health: "Unknown",
              uid: "uid-np",
              parent_refs: [],
              depth: 0,
            },
          ],
          history: [
            {
              id: 5,
              revision: "9bd64a1c12345678",
              deployed_at: "2026-11-28T01:00:00Z",
              deploy_started_at: null,
              source_repo: "https://git.example.com/team/homelab-gitops.git",
              initiated_by: "automated",
            },
            {
              id: 4,
              revision: "rev-nonhex",
              deployed_at: "2026-11-27T01:00:00Z",
              deploy_started_at: null,
              source_repo: "https://git.example.com/team/homelab-gitops.git",
              initiated_by: "alice@example.com",
            },
          ],
        }
      }
      throw new Error(`Unexpected call: ${path}`)
    })
    resetTestSdk({ locale: "zh", apiFetch })

    const Page = plugin.routes![0].element
    render(
      <MemoryRouter initialEntries={["/?app=webshop-api"]}>
        <LocationProbe />
        <Page pluginId="gitops_argocd" />
      </MemoryRouter>,
    )

    // Auto-opened from ?app=webshop-api
    const drawer = await screen.findByTestId("argocd-tree-drawer")
    expect(drawer).toHaveTextContent("webshop-api")

    // Drawer header SHA is 8 chars with commit link
    const detailCommit = await within(drawer).findByTestId("argocd-detail-commit-link")
    expect(detailCommit).toHaveTextContent("@9bd64a1c")
    expect(detailCommit).toHaveAttribute(
      "href",
      "https://git.example.com/team/homelab-gitops/commit/9bd64a1c12345678",
    )

    // Underline tabs styling
    const resourcesTab = within(drawer).getByTestId("argocd-tab-resources")
    expect(resourcesTab.className).toContain("border-b-2")
    expect(resourcesTab).toHaveAttribute("aria-selected", "true")

    // Tree hierarchy indentation + health_message + localized cluster scope + neutral stateless health
    const resTable = within(drawer).getByTestId("argocd-resources-table")
    expect(resTable.querySelector('[data-depth="0"]')).toBeInTheDocument()
    expect(resTable.querySelector('[data-depth="1"]')).toHaveStyle({ paddingLeft: "16px" })
    expect(resTable.querySelector('[data-depth="2"]')).toHaveStyle({ paddingLeft: "32px" })
    expect(resTable).toHaveTextContent("Back-off restarting failed container")
    expect(resTable).toHaveTextContent("集群级")
    expect(resTable).not.toHaveTextContent("未知")

    // Cross-plugin K8s links
    expect(within(drawer).getByTestId("argocd-k8s-jump-Pod-webshop-cron-fail-pod")).toHaveAttribute(
      "href",
      "/p/kubernetes?tab=pods&ns=webshop-api&q=webshop-cron-fail-pod&pod=webshop-cron-fail-pod",
    )
    expect(within(drawer).getByTestId("argocd-k8s-jump-CronJob-webshop-cron")).toHaveAttribute(
      "href",
      "/p/kubernetes?tab=pods&ns=webshop-api&q=webshop-cron",
    )
    expect(within(drawer).getByTestId("argocd-k8s-jump-Job-webshop-cron-fail")).toHaveAttribute(
      "href",
      "/p/kubernetes?tab=pods&ns=webshop-api&q=webshop-cron-fail",
    )
    expect(within(drawer).getByTestId("argocd-k8s-jump-Service-webshop-svc")).toHaveAttribute(
      "href",
      "/p/kubernetes?tab=network&ns=webshop-api&q=webshop-svc",
    )
    expect(within(drawer).getByTestId("argocd-k8s-jump-HTTPRoute-webshop-route")).toHaveAttribute(
      "href",
      "/p/kubernetes?tab=network&ns=webshop-api&q=webshop-route",
    )
    expect(
      within(drawer).getByTestId("argocd-k8s-jump-PersistentVolumeClaim-webshop-data"),
    ).toHaveAttribute(
      "href",
      "/p/kubernetes?tab=network&ns=webshop-api&q=webshop-data",
    )
    expect(within(drawer).queryByTestId("argocd-k8s-jump-Namespace-webshop-api")).toBeNull()
    expect(within(drawer).queryByTestId("argocd-k8s-jump-NetworkPolicy-default-deny")).toBeNull()

    // Non-hex revision in history stays plain text, hex links
    fireEvent.click(within(drawer).getByTestId("argocd-tab-history"))
    expect(await within(drawer).findByTestId("argocd-history-commit-link-5")).toHaveTextContent(
      "9bd64a1c",
    )
    expect(within(drawer).queryByTestId("argocd-history-commit-link-4")).toBeNull()
    expect(within(drawer).getByTestId("argocd-history-table")).toHaveTextContent("rev-nonh")

    // Closing drawer clears ?app= query param
    fireEvent.click(within(drawer).getByRole("button", { name: "关闭" }))
    expect(screen.queryByTestId("argocd-tree-drawer")).toBeNull()
    expect(screen.getByTestId("test-location")).toHaveTextContent("/")
  })
})
