import type { ReliaForgeFrontendPlugin } from "@reliaforge/plugin-sdk"
import { KubernetesPage } from "./KubernetesPage"
import "./styles.css"

export const plugin: ReliaForgeFrontendPlugin = {
  apiVersion: "v1",
  id: "kubernetes",
  meta: {
    name: "Kubernetes",
    nameZh: "Kubernetes",
    description: "Inspect cluster nodes, workloads, pod logs, exec shells, routes, and events.",
    descriptionZh: "查看集群节点、工作负载、Pod 日志与终端、路由及事件。",
  },
  routes: [
    {
      path: "",
      element: KubernetesPage,
    },
  ],
}

export default plugin
