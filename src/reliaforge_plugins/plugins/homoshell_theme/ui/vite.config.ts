import react from "@vitejs/plugin-react"
import { defineConfig } from "vitest/config"
import { reliaforgePluginBuild } from "@reliaforge/plugin-sdk/vite"

export default defineConfig({
  plugins: [
    react(),
    reliaforgePluginBuild({
      pluginId: "homoshell_theme",
      entry: "src/index.tsx",
    }),
  ],
  test: {
    environment: "happy-dom",
    globals: true,
    setupFiles: ["./src/test/setup.ts"],
    include: ["src/**/*.test.{ts,tsx}"],
  },
})
