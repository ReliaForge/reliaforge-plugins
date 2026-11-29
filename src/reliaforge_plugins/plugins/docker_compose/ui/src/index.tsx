import type { ReliaForgeFrontendPlugin } from "@reliaforge/plugin-sdk"
import { DockerComposePage } from "./DockerComposePage"
import "./styles.css"

export const plugin: ReliaForgeFrontendPlugin = {
  apiVersion: "v1",
  id: "docker_compose",
  meta: {
    name: "Docker Compose",
    nameZh: "Docker Compose",
    description: "Docker containers, Compose stack health, logs, config diff, and guarded actions.",
    descriptionZh: "Docker 容器与 Compose 编排栈监控、日志、配置差异及受控操作。",
  },
  routes: [
    {
      path: "",
      element: DockerComposePage,
    },
  ],
}

export default plugin
