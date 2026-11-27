import type { ReliaForgeFrontendPlugin } from "@reliaforge/plugin-sdk"
import { ArgoCdPage } from "./ArgoCdPage"
import "./styles.css"

export const plugin: ReliaForgeFrontendPlugin = {
  apiVersion: "v1",
  id: "gitops_argocd",
  meta: {
    name: "GitOps",
    nameZh: "GitOps",
    description: "Argo CD application sync status, resource tree, and guarded sync.",
    descriptionZh: "Argo CD 应用同步状态、资源树与受控同步。",
  },
  routes: [
    {
      path: "",
      element: ArgoCdPage,
    },
  ],
}

export default plugin
