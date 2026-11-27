import type { ReliaForgeFrontendPlugin } from "@reliaforge/plugin-sdk"
import { InfraHealthWidget, InfraOverviewPage } from "./InfraOverviewPage"
import "./styles.css"

export const plugin: ReliaForgeFrontendPlugin = {
  apiVersion: "v1",
  id: "infra_overview",
  meta: {
    name: "Overview",
    nameZh: "总览",
    description: "Cross-layer infrastructure cockpit for Proxmox, Kubernetes, GitOps, alerts, and services.",
    descriptionZh: "汇集虚拟化、Kubernetes、GitOps、告警与服务目录的运维总览台。",
  },
  routes: [
    {
      path: "",
      element: InfraOverviewPage,
    },
  ],
  overviewWidgets: [
    {
      id: "infra-health",
      title: "Infrastructure Health",
      titleZh: "基础设施态势",
      order: 10,
      span: 2,
      component: InfraHealthWidget,
    },
  ],
}

export default plugin
