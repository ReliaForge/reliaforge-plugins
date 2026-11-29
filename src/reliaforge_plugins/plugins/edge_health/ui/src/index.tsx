import type { ReliaForgeFrontendPlugin } from "@reliaforge/plugin-sdk"
import { EdgeHealthPage } from "./EdgeHealthPage"
import "./styles.css"

export const plugin: ReliaForgeFrontendPlugin = {
  apiVersion: "v1",
  id: "edge_health",
  meta: {
    name: "Edge Health",
    nameZh: "边缘健康",
    description: "Edge endpoint probes, TLS certificate expiry, and DNS verification.",
    descriptionZh: "边缘端点探测、TLS 证书到期监控与 DNS 解析校验。",
  },
  routes: [
    {
      path: "",
      element: EdgeHealthPage,
    },
  ],
}

export default plugin
