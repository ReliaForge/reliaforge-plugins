import type { ReliaForgeFrontendPlugin } from "@reliaforge/plugin-sdk"
import { ObservabilityPage } from "./ObservabilityPage"
import "./styles.css"

export const plugin: ReliaForgeFrontendPlugin = {
  apiVersion: "v1",
  id: "observability",
  routes: [
    {
      path: "",
      element: ObservabilityPage,
    },
  ],
}

export default plugin
