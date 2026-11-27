import type { ReliaForgeFrontendPlugin } from "@reliaforge/plugin-sdk"
import { ArgoCdPage } from "./ArgoCdPage"
import "./styles.css"

export const plugin: ReliaForgeFrontendPlugin = {
  apiVersion: "v1",
  id: "gitops_argocd",
  routes: [
    {
      path: "",
      element: ArgoCdPage,
    },
  ],
}

export default plugin
