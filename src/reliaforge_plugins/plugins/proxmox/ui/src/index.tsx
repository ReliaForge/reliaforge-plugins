import type { ReliaForgeFrontendPlugin } from "@reliaforge/plugin-sdk"
import { ProxmoxPage } from "./ProxmoxPage"
import "./styles.css"

export const plugin: ReliaForgeFrontendPlugin = {
  apiVersion: "v1",
  id: "proxmox",
  meta: {
    name: "Proxmox VE",
    nameZh: "Proxmox VE",
    description: "Manage Proxmox VE hosts, QEMU/LXC guests, storage, tasks, and LXC shells.",
    descriptionZh: "管理 Proxmox 节点、虚拟机与容器、存储池、任务与 LXC 终端。",
  },
  routes: [
    {
      path: "",
      element: ProxmoxPage,
    },
  ],
}

export default plugin
