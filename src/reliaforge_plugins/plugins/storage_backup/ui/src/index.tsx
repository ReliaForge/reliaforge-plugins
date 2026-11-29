import type { ReliaForgeFrontendPlugin } from "@reliaforge/plugin-sdk"
import { StorageBackupPage } from "./StorageBackupPage"
import "./styles.css"

export const plugin: ReliaForgeFrontendPlugin = {
  apiVersion: "v1",
  id: "storage_backup",
  meta: {
    name: "Storage & Backup",
    nameZh: "存储与备份",
    description: "Mountpoint integrity, pool health, and backup freshness SLA checks.",
    descriptionZh: "监控挂载点完整性、存储池健康度与备份 SLA 新鲜度。",
  },
  routes: [
    {
      path: "",
      element: StorageBackupPage,
    },
  ],
}

export default plugin
