import type { ReliaForgeFrontendPlugin } from "@reliaforge/plugin-sdk"
import { ObservabilityPage } from "./ObservabilityPage"
import "./styles.css"

export const plugin: ReliaForgeFrontendPlugin = {
  apiVersion: "v1",
  id: "observability",
  meta: {
    name: "Observability",
    nameZh: "可观测性",
    description: "Loki logs, Prometheus metrics, and Alertmanager alerts.",
    descriptionZh: "Loki 日志、Prometheus 指标与 Alertmanager 告警。",
  },
  routes: [
    {
      path: "",
      element: ObservabilityPage,
    },
  ],
}

export default plugin
