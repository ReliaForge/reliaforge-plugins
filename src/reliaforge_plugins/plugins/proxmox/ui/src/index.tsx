import type { ReliaForgeFrontendPlugin } from "@reliaforge/plugin-sdk"
import { ProxmoxPage } from "./ProxmoxPage"
import "./styles.css"

export const plugin: ReliaForgeFrontendPlugin = {
  apiVersion: "v1",
  id: "proxmox",
  routes: [
    {
      path: "",
      element: ProxmoxPage,
    },
  ],
}

export default plugin
