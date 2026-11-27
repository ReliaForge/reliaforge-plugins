import type { ReliaForgeFrontendPlugin } from "@reliaforge/plugin-sdk"
import { AuditPage } from "./AuditPage"
import "./styles.css"

export const plugin: ReliaForgeFrontendPlugin = {
  apiVersion: "v1",
  id: "ops_audit",
  routes: [
    {
      path: "",
      element: AuditPage,
    },
  ],
}

export default plugin
