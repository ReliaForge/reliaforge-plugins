import type { ReliaForgeFrontendPlugin } from "@reliaforge/plugin-sdk"
import { KubernetesPage } from "./KubernetesPage"
import "./styles.css"

export const plugin: ReliaForgeFrontendPlugin = {
  apiVersion: "v1",
  id: "kubernetes",
  routes: [
    {
      path: "",
      element: KubernetesPage,
    },
  ],
}

export default plugin
