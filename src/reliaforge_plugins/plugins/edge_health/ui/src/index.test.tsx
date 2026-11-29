import { fireEvent, render, screen, waitFor } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import {
  formatCertIssuer,
  formatCertSubject,
  localizeDnsDetail,
  localizeProbeDetail,
  localizeResolver,
  localizeTlsDetail,
} from "./i18n"
import plugin from "./index"
import { resetTestSdk } from "./test/setup"
import type { EdgeHealthSnapshotResponse } from "./types"

function sampleSnapshot(): EdgeHealthSnapshotResponse {
  return {
    configured: true,
    last_probed_at: "2026-11-28T12:00:00Z",
    summary: {
      configured: true,
      targets_total: 3,
      targets_healthy: 2,
      targets_degraded: 1,
      targets_down: 0,
      certs_total: 1,
      certs_expiring_soon: 1,
      certs_expired: 0,
      dns_total: 1,
      dns_failing: 1,
      min_cert_days_remaining: 10,
      issues: [
        {
          id: "gw-tcp",
          kind: "tcp",
          target: "198.51.100.10:8443",
          severity: "warning",
          detail: "Slow TCP connect (45.5 ms)",
        },
        {
          id: "tls-edge",
          kind: "tls",
          target: "edge.example.net:443",
          severity: "warning",
          detail: "Certificate expires in 10 day(s)",
        },
        {
          id: "dns-edge",
          kind: "dns",
          target: "edge.example.net",
          severity: "danger",
          detail: "Expected 198.51.100.10; got 203.0.113.5",
        },
      ],
    },
    targets: [
      {
        id: "gw-http",
        name: "Public Gateway",
        kind: "http",
        target: "https://edge.example.net/healthz",
        status: "healthy",
        status_code: 200,
        latency_ms: 14.5,
        latency_history_ms: [12.1, 13.4, 14.5],
        detail: "HTTP 200 matched expected 200",
        checked_at: "2026-11-28T12:00:00Z",
      },
      {
        id: "gw-tcp",
        name: "Ingress TCP",
        kind: "tcp",
        target: "198.51.100.10:8443",
        status: "degraded",
        status_code: null,
        latency_ms: 45.5,
        latency_history_ms: [20.0, 45.5],
        detail: "Slow TCP connect (45.5 ms)",
        checked_at: "2026-11-28T12:00:00Z",
      },
      {
        id: "gw-single",
        name: "Single Sample API",
        kind: "http",
        target: "http://api.example.net/ready",
        status: "healthy",
        status_code: 200,
        latency_ms: 9.2,
        latency_history_ms: [9.2],
        detail: "HTTP 200 matched expected 200",
        checked_at: "2026-11-28T12:00:00Z",
      },
    ],
    tls_certs: [
      {
        id: "tls-edge",
        host: "edge.example.net",
        port: 443,
        status: "expiring_soon",
        days_remaining: 10,
        not_after: "2026-12-08T12:00:00Z",
        issuer: "countryName=US, organizationName=Let's Encrypt, commonName=YR1",
        subject: "commonName=edge.example.net",
        sans: ["edge.example.net", "*.edge.example.net"],
        detail: "Certificate expires in 10 day(s)",
        checked_at: "2026-11-28T12:00:00Z",
      },
    ],
    dns_checks: [
      {
        id: "dns-edge",
        hostname: "edge.example.net",
        record_type: "A",
        resolver: "system",
        status: "mismatch",
        expected_values: ["198.51.100.10"],
        resolved_values: ["203.0.113.5"],
        latency_ms: 6.2,
        detail: "Expected 198.51.100.10; got 203.0.113.5",
        checked_at: "2026-11-28T12:00:00Z",
      },
    ],
  }
}

describe("edge_health plugin UI", () => {
  beforeEach(() => {
    resetTestSdk()
  })

  it("exports valid v1 plugin descriptor with meta", () => {
    expect(plugin.apiVersion).toBe("v1")
    expect(plugin.id).toBe("edge_health")
    expect(plugin.meta?.name).toBe("Edge Health")
    expect(plugin.meta?.nameZh).toBe("边缘健康")
    expect(plugin.routes).toHaveLength(1)
  })

  it("renders unconfigured state cleanly", async () => {
    resetTestSdk({
      apiFetch: vi.fn(async () => ({
        configured: false,
        last_probed_at: null,
        summary: {
          configured: false,
          targets_total: 0,
          targets_healthy: 0,
          targets_degraded: 0,
          targets_down: 0,
          certs_total: 0,
          certs_expiring_soon: 0,
          certs_expired: 0,
          dns_total: 0,
          dns_failing: 0,
          min_cert_days_remaining: null,
          issues: [],
        },
        targets: [],
        tls_certs: [],
        dns_checks: [],
      })),
    })

    const Page = plugin.routes![0].element
    render(<Page pluginId="edge_health" />)
    expect(await screen.findByTestId("empty-state")).toHaveTextContent("Edge Health not configured")
  })

  it("renders sparklines with min=0, <3 sample indicators, clickable URLs, detail sheets, cross-links, and 1-click Probe Now", async () => {
    let resolveProbe: ((snap: EdgeHealthSnapshotResponse) => void) | null = null
    const apiFetch = vi.fn(async (path: string) => {
      if (path === "/plugins/edge_health/snapshot") {
        return sampleSnapshot()
      }
      if (path === "/plugins/edge_health/snapshot?refresh=true") {
        return await new Promise<EdgeHealthSnapshotResponse>((resolve) => {
          resolveProbe = resolve
        })
      }
      throw new Error(`Unexpected call: ${path}`)
    })
    resetTestSdk({ apiFetch })

    const Page = plugin.routes![0].element
    render(<Page pluginId="edge_health" />)

    // Endpoints tab + StatGrid + Sparklines (min=0) + <3 sample indicators
    const endpointsTable = await screen.findByTestId("edge-endpoints-table")
    expect(endpointsTable).toHaveTextContent("Public Gateway")
    expect(endpointsTable).toHaveTextContent("14.5 ms")
    const sparkline = screen.getByRole("img", { name: "Public Gateway Latency" })
    expect(sparkline).toHaveAttribute("data-points", "3")
    expect(sparkline).toHaveAttribute("data-min", "0")

    // <3 samples must NOT render distorted sparkline SVG; show compact sample indicator instead
    expect(screen.queryByRole("img", { name: "Ingress TCP Latency" })).toBeNull()
    expect(screen.queryByRole("img", { name: "Single Sample API Latency" })).toBeNull()
    expect(screen.getByTestId("sparkline-pending-gw-tcp")).toHaveTextContent("2 samples")
    expect(screen.getByTestId("sparkline-pending-gw-tcp")).toHaveTextContent("45.5 ms")
    expect(screen.getByTestId("sparkline-pending-gw-single")).toHaveTextContent("1 sample")
    expect(screen.getByTestId("sparkline-pending-gw-single")).toHaveTextContent("9.2 ms")

    expect(screen.getByTestId("edge-stat-grid")).toHaveTextContent("2 / 3")
    expect(screen.getByTestId("edge-stat-grid")).toHaveTextContent("10d")
    expect(screen.getByTestId("edge-stat-grid")).toHaveTextContent("23.1 ms")

    // Mobile column priority: status and latency_ms are always visible (no hideBelow)
    const statusHeader = endpointsTable.querySelector('th[data-col-id="status"]')
    const latencyHeader = endpointsTable.querySelector('th[data-col-id="latency_ms"]')
    expect(statusHeader).not.toHaveAttribute("data-hide-below")
    expect(latencyHeader).not.toHaveAttribute("data-hide-below")

    // Tab bar uses overflow-x-auto and tabs use whitespace-nowrap shrink-0
    const tablist = screen.getByRole("tablist")
    expect(tablist.className).toContain("overflow-x-auto")
    for (const tabBtn of screen.getAllByRole("tab")) {
      expect(tabBtn.className).toContain("whitespace-nowrap")
      expect(tabBtn.className).toContain("shrink-0")
    }

    // External URL link opens in new tab and does not trigger row sheet via stopPropagation
    const extLink = screen.getByRole("link", { name: "https://edge.example.net/healthz" })
    expect(extLink).toHaveAttribute("target", "_blank")
    expect(extLink).toHaveAttribute("rel", "noreferrer")
    extLink.addEventListener("click", (e) => e.preventDefault(), { once: true })
    fireEvent.click(extLink)
    expect(screen.queryByTestId("edge-endpoint-sheet")).toBeNull()

    // Toolbar triage link points to endpoint_triage
    expect(screen.getByTestId("edge-endpoints-triage-link")).toHaveAttribute("href", "/p/endpoint_triage")

    // Row click opens Endpoint Detail Sheet with triage link
    fireEvent.click(screen.getByText("Ingress TCP"))
    const endpointSheet = await screen.findByTestId("edge-endpoint-sheet")
    expect(endpointSheet).toHaveTextContent("198.51.100.10:8443")
    expect(endpointSheet).toHaveTextContent("Slow TCP connect (45.5 ms)")
    expect(screen.getByTestId("edge-endpoint-sheet-triage")).toHaveAttribute("href", "/p/endpoint_triage")
    fireEvent.click(screen.getByRole("button", { name: "Close" }))
    expect(screen.queryByTestId("edge-endpoint-sheet")).toBeNull()

    // Switch to TLS Certificates tab: Subject + clean CA issuer + clickable cue + SAN Sheet
    fireEvent.click(screen.getByRole("tab", { name: /TLS Certificates/i }))
    const tlsTable = await screen.findByTestId("edge-tls-table")
    expect(tlsTable).toHaveTextContent("edge.example.net:443")
    expect(tlsTable).toHaveTextContent("Let's Encrypt (YR1)")
    expect(tlsTable.querySelector('td[data-col-id="subject"]')).toHaveTextContent("edge.example.net")
    fireEvent.click(screen.getByText("edge.example.net:443"))

    const tlsSheet = await screen.findByTestId("edge-tls-sheet")
    expect(tlsSheet).toHaveTextContent("Let's Encrypt (YR1)")
    expect(tlsSheet).toHaveTextContent("*.edge.example.net")
    expect(screen.getByTestId("edge-tls-sheet-triage")).toHaveAttribute("href", "/p/endpoint_triage")
    fireEvent.click(screen.getByRole("button", { name: "Close" }))
    expect(screen.queryByTestId("edge-tls-sheet")).toBeNull()

    // Switch to DNS Checks tab: Status & Latency prioritized + DNS Sheet + dns_cache_ops link
    fireEvent.click(screen.getByRole("tab", { name: /DNS Checks/i }))
    const dnsTable = await screen.findByTestId("edge-dns-table")
    expect(dnsTable.querySelector('th[data-col-id="status"]')).not.toHaveAttribute("data-hide-below")
    expect(dnsTable.querySelector('th[data-col-id="latency_ms"]')).not.toHaveAttribute("data-hide-below")
    expect(dnsTable).toHaveTextContent("203.0.113.5")
    expect(screen.getByTestId("edge-dns-triage-link")).toHaveAttribute("href", "/p/dns_cache_ops")
    fireEvent.click(screen.getByText("edge.example.net"))

    const dnsSheet = await screen.findByTestId("edge-dns-sheet")
    expect(dnsSheet).toHaveTextContent("Expected 198.51.100.10; got 203.0.113.5")
    expect(screen.getByTestId("edge-dns-sheet-triage")).toHaveAttribute("href", "/p/dns_cache_ops")
    fireEvent.click(screen.getByRole("button", { name: "Close" }))

    // Trigger 1-click Probe Now: NO modal dialog, shows probing state, calls ?refresh=true, shows fresh timestamp notice
    const probeBtn = screen.getByTestId("edge-probe-now-btn")
    fireEvent.click(probeBtn)
    expect(screen.queryByRole("dialog")).toBeNull()
    expect(probeBtn).toBeDisabled()
    expect(probeBtn).toHaveTextContent("Probing...")

    const refreshed = sampleSnapshot()
    refreshed.last_probed_at = "2026-11-28T12:05:30Z"
    resolveProbe!(refreshed)

    const notice = await screen.findByTestId("edge-action-notice")
    expect(notice).toHaveTextContent("Probed 3 endpoint(s), 1 TLS cert(s), 1 DNS check(s)")
    expect(notice).toHaveTextContent("2026-11-28 12:05:30 UTC")
    await waitFor(() => expect(probeBtn).not.toBeDisabled())
    expect(apiFetch).toHaveBeenCalledWith("/plugins/edge_health/snapshot?refresh=true")
  })

  it("renders Chinese locale cleanly with localized diagnostic details and resolver", async () => {
    const apiFetch = vi.fn(async (path: string) => {
      if (path === "/plugins/edge_health/snapshot?refresh=true") {
        const snap = sampleSnapshot()
        snap.last_probed_at = "2026-11-28T12:10:00Z"
        return snap
      }
      return sampleSnapshot()
    })
    resetTestSdk({ locale: "zh", apiFetch })

    const Page = plugin.routes![0].element
    render(<Page pluginId="edge_health" />)

    expect(await screen.findByTestId("edge-endpoints-table")).toHaveTextContent("HTTP 200 正常")
    expect(screen.getByTestId("edge-endpoints-table")).toHaveTextContent("TCP 连接偏慢 (45.5 ms)")
    expect(screen.getByTestId("sparkline-pending-gw-tcp")).toHaveTextContent("2 次采样")
    expect(screen.getByTestId("sparkline-pending-gw-single")).toHaveTextContent("1 次采样")
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("边缘健康")
    expect(screen.getByTestId("edge-probe-now-btn")).toHaveTextContent("立即探测")
    expect(screen.getByTestId("page-header-meta")).toHaveTextContent("3 项异常")
    expect(screen.getByRole("tab", { name: /TLS 证书/ })).toBeInTheDocument()
    expect(screen.getByRole("tab", { name: /DNS 检查/ })).toBeInTheDocument()

    // Check TLS detail localization in ZH sheet
    fireEvent.click(screen.getByRole("tab", { name: /TLS 证书/ }))
    fireEvent.click(await screen.findByText("edge.example.net:443"))
    expect(await screen.findByTestId("edge-tls-sheet")).toHaveTextContent("将在 10 天后过期")
    fireEvent.click(screen.getByRole("button", { name: "关闭" }))

    // Check DNS resolver & detail localization in ZH table & sheet
    fireEvent.click(screen.getByRole("tab", { name: /DNS 检查/ }))
    const dnsTable = await screen.findByTestId("edge-dns-table")
    expect(dnsTable).toHaveTextContent("系统默认")
    fireEvent.click(screen.getByText("edge.example.net"))
    expect(await screen.findByTestId("edge-dns-sheet")).toHaveTextContent(
      "解析不匹配：期望 198.51.100.10，实际 203.0.113.5",
    )
    fireEvent.click(screen.getByRole("button", { name: "关闭" }))

    // 1-click ZH Probe Now notice
    fireEvent.click(screen.getByTestId("edge-probe-now-btn"))
    const zhNotice = await screen.findByTestId("edge-action-notice")
    expect(zhNotice).toHaveTextContent("已探测 3 个端点、1 张 TLS 证书、1 项 DNS 检查")
    expect(zhNotice).toHaveTextContent("2026-11-28 12:10:00 UTC")
  })

  it("localizes all backend diagnostic strings and formats RDN issuers", () => {
    expect(localizeProbeDetail("HTTP 200 matched expected 200", "zh")).toBe("HTTP 200 正常")
    expect(localizeProbeDetail("Slow HTTP 200 response (4200.0 ms)", "zh")).toBe(
      "HTTP 200 响应偏慢 (4200.0 ms)",
    )
    expect(localizeProbeDetail("Unexpected HTTP 302 (expected 200)", "zh")).toBe(
      "返回 HTTP 302（期望 200）",
    )
    expect(localizeProbeDetail("HTTP probe failed (ConnectError)", "zh")).toBe(
      "HTTP 探测失败 (ConnectError)",
    )
    expect(localizeProbeDetail("TCP connect succeeded (3.2 ms)", "zh")).toBe("TCP 连通正常 (3.2 ms)")
    expect(localizeProbeDetail("TCP connect succeeded", "zh")).toBe("TCP 连通正常")
    expect(localizeProbeDetail("TCP probe failed (TimeoutError)", "zh")).toBe(
      "TCP 连接失败 (TimeoutError)",
    )
    expect(localizeProbeDetail("TCP connect failed (OSError)", "zh")).toBe(
      "TCP 连接失败 (OSError)",
    )

    expect(localizeTlsDetail("Valid for 82 day(s)", "zh")).toBe("剩余有效 82 天")
    expect(localizeTlsDetail("Certificate expires in 5 day(s)", "zh")).toBe("将在 5 天后过期")
    expect(localizeTlsDetail("Certificate expired", "zh")).toBe("证书已过期")
    expect(localizeTlsDetail("Certificate expired (-2d remaining)", "zh")).toBe(
      "证书已过期（已超期 2 天）",
    )

    expect(localizeDnsDetail("Resolved 2 A record(s)", "zh")).toBe("已解析 2 条 A 记录")
    expect(localizeDnsDetail("DNS resolved 3 record(s)", "zh")).toBe("DNS 已解析 3 条记录")
    expect(localizeDnsDetail("DNS resolution failed: timed out", "zh")).toBe(
      "DNS 解析失败: timed out",
    )
    expect(localizeResolver("system", "zh")).toBe("系统默认")
    expect(localizeResolver("198.51.100.53", "zh")).toBe("198.51.100.53")

    expect(formatCertIssuer("countryName=US, organizationName=Let's Encrypt, commonName=YR1")).toBe(
      "Let's Encrypt (YR1)",
    )
    expect(formatCertIssuer("organizationName=Example CA, commonName=Example CA")).toBe("Example CA")
    expect(formatCertSubject("countryName=US, commonName=edge.example.net")).toBe(
      "edge.example.net",
    )
  })

  it("handles API errors with retry and empty SAN list in TLS sheet", async () => {
    let attempts = 0
    const apiFetch = vi.fn(async (path: string) => {
      if (path === "/plugins/edge_health/snapshot") {
        attempts += 1
        if (attempts === 1) {
          throw new Error("Backend offline")
        }
        const snap = sampleSnapshot()
        snap.summary.issues = []
        snap.summary.targets_degraded = 0
        snap.summary.dns_failing = 0
        snap.tls_certs[0] = {
          ...snap.tls_certs[0],
          status: "expired",
          days_remaining: -1,
          sans: [],
        }
        return snap
      }
      throw new Error(`Unexpected call: ${path}`)
    })
    resetTestSdk({ apiFetch })

    const Page = plugin.routes![0].element
    render(<Page pluginId="edge_health" />)

    expect(await screen.findByTestId("error-state")).toHaveTextContent("Backend offline")
    fireEvent.click(screen.getByRole("button", { name: "Retry" }))
    expect(await screen.findByTestId("page-header-meta")).toHaveTextContent("All checks passing")

    fireEvent.click(screen.getByRole("tab", { name: /TLS Certificates/i }))
    fireEvent.click(await screen.findByText("edge.example.net:443"))
    expect(await screen.findByTestId("edge-tls-sheet")).toHaveTextContent("No SANs recorded")
  })
})
