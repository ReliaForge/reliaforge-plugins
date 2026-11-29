import { fireEvent, render, screen, within } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import plugin from "./index"
import { resetTestSdk } from "./test/setup"
import type { StorageBackupSnapshotResponse } from "./types"

function sampleSnapshot(): StorageBackupSnapshotResponse {
  return {
    configured: true,
    last_checked_at: "2026-11-28T12:00:00Z",
    summary: {
      configured: true,
      mounts_total: 2,
      mounts_healthy: 1,
      mounts_unhealthy: 1,
      pools_total: 1,
      pools_degraded: 1,
      backups_total: 2,
      backups_fresh: 1,
      backups_stale: 1,
      backups_failed: 0,
      issues: [
        {
          id: "mount:nfs-media",
          kind: "mount",
          target: "Media Share",
          severity: "danger",
          detail: "Directory is not an active mountpoint",
        },
        {
          id: "pool:tank",
          kind: "pool",
          target: "Tank ZFS",
          severity: "danger",
          detail: "state=degraded; error_count=2",
        },
        {
          id: "backup:pg-daily",
          kind: "backup",
          target: "Postgres Daily",
          severity: "warning",
          detail: "Backup age 30.0h exceeds SLA 24.0h",
        },
      ],
    },
    mounts: [
      {
        id: "nfs-media",
        name: "Media Share",
        path: "/mnt/media",
        kind: "nfs",
        mounted: false,
        sentinel_ok: false,
        non_empty: false,
        total_bytes: 0,
        used_bytes: 0,
        free_bytes: 0,
        used_percent: 0,
        status: "unmounted",
        detail: "Directory is not an active mountpoint",
        checked_at: "2026-11-28T12:00:00Z",
      },
      {
        id: "local-var",
        name: "Var Data",
        path: "/var/data",
        kind: "local",
        mounted: true,
        sentinel_ok: true,
        non_empty: true,
        total_bytes: 1099511627776,
        used_bytes: 704786953404,
        free_bytes: 394724674372,
        used_percent: 64.1,
        status: "healthy",
        detail: "Mounted (64.1% used)",
        checked_at: "2026-11-28T12:00:00Z",
      },
    ],
    pools: [
      {
        id: "tank",
        name: "Tank ZFS",
        backend: "zfs",
        source: "local",
        node: null,
        state: "degraded",
        scrub_status: "errors",
        last_scrub_at: "2026-11-27T04:00:00Z",
        error_count: 2,
        total_bytes: 4398046511104,
        used_bytes: 3298534883328,
        free_bytes: 1099511627776,
        used_percent: 75.0,
        status: "degraded",
        detail: "state=degraded; scrub errors; error_count=2",
        checked_at: "2026-11-28T12:00:00Z",
      },
    ],
    backups: [
      {
        id: "pg-daily",
        name: "Postgres Daily",
        kind: "directory",
        source: "local",
        node: null,
        last_snapshot_id: "pg-20261127.sql",
        last_success_at: "2026-11-27T06:00:00Z",
        age_hours: 30.0,
        max_age_hours: 24.0,
        size_bytes: 2147483648,
        status: "stale",
        detail: "Backup age 30.0h exceeds SLA 24.0h",
        checked_at: "2026-11-28T12:00:00Z",
      },
      {
        id: "restic-offsite",
        name: "Offsite Restic",
        kind: "http",
        source: "local",
        node: null,
        last_snapshot_id: "restic-20261128",
        last_success_at: "2026-11-28T10:00:00Z",
        age_hours: 2.0,
        max_age_hours: 12.0,
        size_bytes: 5368709120,
        status: "fresh",
        detail: "Latest backup within SLA (2.0h <= 12.0h)",
        checked_at: "2026-11-28T12:00:00Z",
      },
    ],
    disks: [],
  }
}

function proxmoxFederatedSnapshot(): StorageBackupSnapshotResponse {
  return {
    configured: true,
    last_checked_at: "2026-11-29T10:00:00Z",
    summary: {
      configured: true,
      mounts_total: 1,
      mounts_healthy: 1,
      mounts_unhealthy: 0,
      pools_total: 2,
      pools_degraded: 0,
      backups_total: 1,
      backups_fresh: 1,
      backups_stale: 0,
      backups_failed: 0,
      issues: [
        {
          id: "disk:pve-disk:pve:/dev/nvme1n1",
          kind: "pool",
          target: "pve / Samsung 980 PRO",
          severity: "warning",
          detail: "/dev/nvme1n1: Wearout warning: 31% remaining",
        },
        {
          id: "disk:pve-disk:pve:/dev/sda",
          kind: "pool",
          target: "pve / Crucial MX500",
          severity: "danger",
          detail: "/dev/sda: Wearout critical: 12% remaining",
        },
      ],
    },
    mounts: [
      {
        id: "data-vol",
        name: "ReliaForge Data Volume",
        path: "/var/lib/reliaforge",
        kind: "local",
        mounted: true,
        sentinel_ok: true,
        non_empty: true,
        total_bytes: 214748364800,
        used_bytes: 137653701836,
        free_bytes: 77094662964,
        used_percent: 64.1,
        status: "healthy",
        detail: "Mounted (64.1% used)",
        checked_at: "2026-11-29T10:00:00Z",
      },
    ],
    pools: [
      {
        id: "pve:pve:local-lvm",
        name: "pve / local-lvm",
        backend: "proxmox",
        source: "proxmox",
        node: "pve",
        state: "online",
        scrub_status: "unknown",
        last_scrub_at: null,
        error_count: 0,
        total_bytes: 405874409472,
        used_bytes: 282082714583,
        free_bytes: 123791694889,
        used_percent: 69.5,
        status: "healthy",
        detail: "PVE lvmthin active (69.5% used)",
        checked_at: "2026-11-29T10:00:00Z",
      },
      {
        id: "pve:pve:vol2-media",
        name: "pve / vol2-media",
        backend: "proxmox",
        source: "proxmox",
        node: "pve",
        state: "online",
        scrub_status: "unknown",
        last_scrub_at: null,
        error_count: 0,
        total_bytes: 13194139533312,
        used_bytes: 2955487255462,
        free_bytes: 10238652277850,
        used_percent: 22.4,
        status: "healthy",
        detail: "PVE dir active (22.4% used)",
        checked_at: "2026-11-29T10:00:00Z",
      },
    ],
    disks: [
      {
        id: "pve-disk:pve:/dev/nvme0n1",
        node: "pve",
        devpath: "/dev/nvme0n1",
        model: "WD Black SN850X",
        disk_type: "nvme",
        size_bytes: 1000204886016,
        health: "PASSED",
        wearout: 85,
        temperature_c: 38,
        used: "LVM",
        status: "healthy",
        detail: "SMART PASSED",
      },
      {
        id: "pve-disk:pve:/dev/nvme1n1",
        node: "pve",
        devpath: "/dev/nvme1n1",
        model: "Samsung 980 PRO",
        disk_type: "nvme",
        size_bytes: 1000204886016,
        health: "PASSED",
        wearout: 31,
        temperature_c: 42,
        used: "ZFS",
        status: "warning",
        detail: "Wearout warning: 31% remaining",
      },
      {
        id: "pve-disk:pve:/dev/sda",
        node: "pve",
        devpath: "/dev/sda",
        model: "Crucial MX500",
        disk_type: "ssd",
        size_bytes: 2000398934016,
        health: "PASSED",
        wearout: 12,
        temperature_c: 45,
        used: "",
        status: "danger",
        detail: "Wearout critical: 12% remaining",
      },
    ],
    backups: [
      {
        id: "pve-backup:pve",
        name: "Proxmox pve (vzdump)",
        kind: "proxmox_vzdump",
        source: "proxmox",
        node: "pve",
        last_snapshot_id: "homelab-k3s-01 (#102)",
        last_success_at: "2026-11-29T04:00:00Z",
        age_hours: 13.6,
        max_age_hours: 48,
        size_bytes: 5368709120,
        status: "fresh",
        detail: "13 recent jobs, 0 failed · latest: homelab-k3s-01 (102)",
        checked_at: "2026-11-29T10:00:00Z",
      },
    ],
  }
}

describe("storage_backup plugin UI", () => {
  beforeEach(() => {
    resetTestSdk()
  })

  it("exports valid v1 plugin descriptor with bilingual metadata", () => {
    expect(plugin.apiVersion).toBe("v1")
    expect(plugin.id).toBe("storage_backup")
    expect(plugin.meta?.name).toBe("Storage & Backup")
    expect(plugin.meta?.nameZh).toBe("存储与备份")
    expect(plugin.routes).toHaveLength(1)
  })

  it("renders unconfigured state with helpful plugin cross-links", async () => {
    resetTestSdk({
      apiFetch: vi.fn(async () => ({
        configured: false,
        last_checked_at: null,
        summary: {
          configured: false,
          mounts_total: 0,
          mounts_healthy: 0,
          mounts_unhealthy: 0,
          pools_total: 0,
          pools_degraded: 0,
          backups_total: 0,
          backups_fresh: 0,
          backups_stale: 0,
          backups_failed: 0,
          issues: [],
        },
        mounts: [],
        pools: [],
        backups: [],
        disks: [],
      })),
    })

    const Page = plugin.routes![0].element
    render(<Page pluginId="storage_backup" />)
    const empty = await screen.findByTestId("empty-state")
    expect(empty).toHaveTextContent("Storage & Backup not configured")
    expect(within(empty).getByRole("link", { name: "Open Proxmox" })).toHaveAttribute(
      "href",
      "/p/proxmox",
    )
    expect(within(empty).getByRole("link", { name: "Open Backup Verify" })).toHaveAttribute(
      "href",
      "/p/backup_verify",
    )
  })

  it("renders mountpoint unmount alert, degraded pool, stale backup SLA, diagnostic sheet, and 1-click check_now refresh", async () => {
    const snap = sampleSnapshot()
    const apiFetch = vi.fn(async (path: string) => {
      if (path === "/plugins/storage_backup/snapshot") {
        return snap
      }
      if (path === "/plugins/storage_backup/snapshot?refresh=true") {
        return snap
      }
      throw new Error(`Unexpected call: ${path}`)
    })
    resetTestSdk({ apiFetch })

    const Page = plugin.routes![0].element
    render(<Page pluginId="storage_backup" />)

    // Header summary badges and 4 equal-height stat tiles (all have detail lines)
    const mountsTable = await screen.findByTestId("storage-mounts-table")
    expect(mountsTable).toHaveTextContent("Media Share")
    expect(mountsTable).toHaveTextContent("Unmounted")
    expect(mountsTable).toHaveTextContent("Sentinel Missing")

    const meta = screen.getByTestId("page-header-meta")
    expect(meta).toHaveTextContent("1 unhealthy mounts")
    expect(meta).toHaveTextContent("1 degraded pools")
    expect(meta).toHaveTextContent("1 stale backups")

    const tiles = screen.getAllByTestId("stat-tile")
    expect(tiles).toHaveLength(4)
    expect(tiles[0]).toHaveTextContent("1/2")
    expect(tiles[0]).toHaveTextContent("1 unhealthy")
    expect(tiles[1]).toHaveTextContent("0/1")
    expect(tiles[1]).toHaveTextContent("1 degraded")
    expect(tiles[2]).toHaveTextContent("1/2")
    expect(tiles[2]).toHaveTextContent("1 fresh")
    expect(tiles[3]).toHaveTextContent("1 stale · 0 failed")

    // Tabs use pill counters rather than "(1)" parentheses
    const poolsTab = screen.getByRole("tab", { name: /Storage Pools/i })
    expect(poolsTab.textContent).not.toContain("(1)")
    expect(poolsTab).toHaveTextContent("1")

    // Switch to Storage Pools tab
    fireEvent.click(poolsTab)
    const poolsTable = await screen.findByTestId("storage-pools-table")
    expect(poolsTable).toHaveTextContent("Tank ZFS")
    expect(poolsTable).toHaveTextContent("Local")
    expect(poolsTable).toHaveTextContent("3.00 TiB / 4.00 TiB")
    expect(poolsTable).toHaveTextContent("2 errors")

    // Switch to Backup SLA tab and open diagnostic Sheet
    fireEvent.click(screen.getByRole("tab", { name: /Backup SLA/i }))
    const backupsTable = await screen.findByTestId("storage-backups-table")
    expect(backupsTable).toHaveTextContent("Postgres Daily")
    expect(backupsTable).toHaveTextContent("30.0h / 24h")
    expect(backupsTable).toHaveTextContent("2.00 GiB")

    fireEvent.click(screen.getByText("Postgres Daily"))
    const sheet = await screen.findByTestId("storage-detail-sheet")
    expect(sheet).toHaveTextContent("Backup SLA Diagnostics")
    expect(sheet).toHaveTextContent("Backup age 30.0h exceeds SLA 24.0h")
    fireEvent.click(screen.getByRole("button", { name: "Close" }))
    expect(screen.queryByTestId("storage-detail-sheet")).toBeNull()

    // 1-click Check Now refreshes via GET /snapshot?refresh=true with NO modal dialog
    fireEvent.click(screen.getByTestId("check-now-btn"))
    expect(screen.queryByRole("dialog")).toBeNull()
    expect(await screen.findByTestId("storage-action-notice")).toHaveTextContent("Checked 2 mounts")
    expect(
      apiFetch.mock.calls.some(([path]) => path === "/plugins/storage_backup/snapshot?refresh=true"),
    ).toBe(true)
  })

  it("shows neutral dash instead of green 0/0 and renders helpful empty states without dead search bars", async () => {
    const mountsOnly: StorageBackupSnapshotResponse = {
      configured: true,
      last_checked_at: "2026-11-29T10:00:00Z",
      summary: {
        configured: true,
        mounts_total: 1,
        mounts_healthy: 1,
        mounts_unhealthy: 0,
        pools_total: 0,
        pools_degraded: 0,
        backups_total: 0,
        backups_fresh: 0,
        backups_stale: 0,
        backups_failed: 0,
        issues: [],
      },
      mounts: [proxmoxFederatedSnapshot().mounts[0]],
      pools: [],
      backups: [],
      disks: [],
    }
    resetTestSdk({
      apiFetch: vi.fn(async () => mountsOnly),
    })

    const Page = plugin.routes![0].element
    render(<Page pluginId="storage_backup" />)

    await screen.findByTestId("storage-mounts-table")
    const tiles = screen.getAllByTestId("stat-tile")
    expect(tiles[0]).toHaveTextContent("1/1")
    expect(tiles[1]).toHaveTextContent("—")
    expect(tiles[1]).toHaveAttribute("data-tone", "default")
    expect(tiles[1]).toHaveTextContent("Not configured")
    expect(tiles[2]).toHaveTextContent("—")
    expect(tiles[2]).toHaveAttribute("data-tone", "default")
    expect(tiles[3]).toHaveTextContent("—")
    expect(tiles[3]).toHaveAttribute("data-tone", "default")

    // Empty Storage Pools tab shows helpful empty state + Proxmox link, NO dead searchbox
    fireEvent.click(screen.getByRole("tab", { name: /Storage Pools/i }))
    const emptyPools = await screen.findByTestId("empty-state")
    expect(emptyPools).toHaveTextContent("No storage pools configured")
    expect(within(emptyPools).getByRole("link", { name: "Open Proxmox" })).toHaveAttribute(
      "href",
      "/p/proxmox",
    )
    expect(screen.queryByRole("searchbox")).toBeNull()

    // Empty Backup SLA tab shows links to Proxmox & Backup Verify, NO dead searchbox
    fireEvent.click(screen.getByRole("tab", { name: /Backup SLA/i }))
    const emptyBackups = await screen.findByTestId("empty-state")
    expect(emptyBackups).toHaveTextContent("No backup targets configured")
    expect(within(emptyBackups).getByRole("link", { name: "Open Backup Verify" })).toHaveAttribute(
      "href",
      "/p/backup_verify",
    )
    expect(screen.queryByRole("searchbox")).toBeNull()
  })

  it("renders federated Proxmox pools, SMART disk wearout warnings, vzdump SLAs, and localized ZH details", async () => {
    resetTestSdk({
      locale: "zh",
      apiFetch: vi.fn(async () => proxmoxFederatedSnapshot()),
    })

    const Page = plugin.routes![0].element
    render(<Page pluginId="storage_backup" />)

    // Mountpoint detail sheet translates "Mounted (64.1% used)" cleanly
    const mountsTable = await screen.findByTestId("storage-mounts-table")
    fireEvent.click(within(mountsTable).getByText("ReliaForge Data Volume"))
    const mountSheet = await screen.findByTestId("storage-detail-sheet")
    expect(mountSheet).toHaveTextContent("已挂载（已用 64.1%）")
    expect(mountSheet.textContent).not.toContain("Mounted (64.1% used)")
    fireEvent.click(screen.getByRole("button", { name: "关闭" }))

    // Switch to Pools tab and verify Proxmox pools + Physical Disks SMART table
    fireEvent.click(screen.getByRole("tab", { name: /存储池/ }))
    const poolsTable = await screen.findByTestId("storage-pools-table")
    expect(poolsTable).toHaveTextContent("pve / local-lvm")
    expect(poolsTable).toHaveTextContent("Proxmox")

    const disksTable = await screen.findByTestId("storage-disks-table")
    expect(disksTable).toHaveTextContent("Samsung 980 PRO")
    expect(disksTable).toHaveTextContent("31%")
    expect(disksTable).toHaveTextContent("12%")
    expect(disksTable).toHaveTextContent("42°C")
    expect(disksTable).toHaveTextContent("正常")
    expect(disksTable.textContent).not.toContain("PASSED")

    // Check wearout warning & danger badge tones
    expect(within(disksTable).getByText("31%")).toHaveAttribute("data-tone", "warning")
    expect(within(disksTable).getByText("12%")).toHaveAttribute("data-tone", "danger")

    // Open Disk SMART Sheet and verify ZH localization
    fireEvent.click(within(disksTable).getByText("Samsung 980 PRO"))
    const diskSheet = await screen.findByTestId("storage-detail-sheet")
    expect(diskSheet).toHaveTextContent("物理磁盘 SMART 诊断详情")
    expect(diskSheet).toHaveTextContent("剩余寿命告警：31%")
    fireEvent.click(screen.getByRole("button", { name: "关闭" }))

    // Switch to Backup SLA tab and verify federated Proxmox vzdump entry & ZH detail
    fireEvent.click(screen.getByRole("tab", { name: /备份 SLA/ }))
    const backupsTable = await screen.findByTestId("storage-backups-table")
    expect(backupsTable).toHaveTextContent("Proxmox pve (vzdump)")
    expect(backupsTable).toHaveTextContent("PVE vzdump")
    fireEvent.click(within(backupsTable).getByText("Proxmox pve (vzdump)"))
    const backupSheet = await screen.findByTestId("storage-detail-sheet")
    expect(backupSheet).toHaveTextContent("近期 13 次任务，0 次失败 · 最新：homelab-k3s-01 (102)")
  })

  it("defaults to Storage Pools tab when mounts are empty and Proxmox pools are federated", async () => {
    const pveOnly = proxmoxFederatedSnapshot()
    pveOnly.mounts = []
    pveOnly.summary.mounts_total = 0
    pveOnly.summary.mounts_healthy = 0

    resetTestSdk({
      apiFetch: vi.fn(async () => pveOnly),
    })

    const Page = plugin.routes![0].element
    render(<Page pluginId="storage_backup" />)

    expect(await screen.findByTestId("storage-pools-table")).toHaveTextContent("pve / local-lvm")
    expect(screen.getByRole("tab", { name: /Storage Pools/i })).toHaveAttribute(
      "aria-selected",
      "true",
    )
    expect(screen.getByTestId("page-header-meta")).toHaveTextContent("2 disk alerts")
    expect(screen.getAllByTestId("stat-tile")[1]).toHaveTextContent("2 healthy · 2 disk alerts")
    expect(screen.getByTestId("storage-disks-section")).toHaveTextContent("2 disk alerts")
  })

  it("uses singular '1 disk alert' in EN header, Storage Pools tile, and Physical Disks section", async () => {
    const singleAlertSnap = proxmoxFederatedSnapshot()
    singleAlertSnap.disks = (singleAlertSnap.disks ?? []).slice(0, 2)

    resetTestSdk({
      apiFetch: vi.fn(async () => singleAlertSnap),
    })

    const Page = plugin.routes![0].element
    render(<Page pluginId="storage_backup" />)

    const meta = await screen.findByTestId("page-header-meta")
    expect(meta).toHaveTextContent("1 disk alert")
    expect(meta.textContent).not.toContain("1 disk alerts")

    const poolsTile = screen.getAllByTestId("stat-tile")[1]
    expect(poolsTile).toHaveTextContent("2 healthy · 1 disk alert")
    expect(poolsTile.textContent).not.toContain("1 disk alerts")

    fireEvent.click(screen.getByRole("tab", { name: /Storage Pools/i }))
    const disksSection = await screen.findByTestId("storage-disks-section")
    expect(disksSection).toHaveTextContent("1 disk alert")
    expect(disksSection.textContent).not.toContain("1 disk alerts")
  })
})
