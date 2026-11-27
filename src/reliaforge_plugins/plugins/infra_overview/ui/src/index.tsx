import type { ReliaForgeFrontendPlugin } from "@reliaforge/plugin-sdk"
import { InfraHealthWidget, InfraOverviewPage } from "./InfraOverviewPage"
import "./styles.css"

export const plugin: ReliaForgeFrontendPlugin = {
  apiVersion: "v1",
  id: "infra_overview",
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
