import type { ReliaForgeFrontendPlugin } from "@reliaforge/plugin-sdk"
import { AuditPage } from "./AuditPage"
import "./styles.css"

export const plugin: ReliaForgeFrontendPlugin = {
  apiVersion: "v1",
  id: "ops_audit",
  meta: {
    name: "Audit",
    nameZh: "审计",
    description: "Append-only SQLite audit log for platform and infrastructure actions.",
    descriptionZh: "平台与基础设施操作的持久化审计记录。",
  },
  routes: [
    {
      path: "",
      element: AuditPage,
    },
  ],
}

export default plugin
