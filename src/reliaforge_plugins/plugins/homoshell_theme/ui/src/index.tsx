import type { ConsoleThemeDefinition, ReliaForgeFrontendPlugin } from "@reliaforge/plugin-sdk"
import "./styles.css"

export const homoshellPc98Theme: ConsoleThemeDefinition = {
  id: "homoshell-pc98",
  label: "HomoShell PC-98",
  labelZh: "HomoShell 复古终端",
  cssClass: "theme-homoshell-pc98",
  tokens: {
    canvas: "6 10 9",
    panel: "10 16 14",
    ink: "214 250 232",
    muted: "134 179 159",
    line: "34 78 62",
    accent: "0 230 168",
    "accent-ink": "3 26 19",
    "accent-soft": "13 46 37",
    danger: "255 92 108",
    "danger-button-ink": "24 4 8",
    "danger-soft": "56 16 22",
    "danger-ink": "255 186 194",
    "success-soft": "12 46 34",
    "success-ink": "110 245 190",
    "warning-soft": "52 38 12",
    "warning-ink": "255 214 112",
    "neutral-soft": "18 30 26",
    "neutral-ink": "184 220 202",
    inverse: "3 6 5",
    "inverse-ink": "214 250 232",
    "inverse-muted": "120 168 148",
    "code-ink": "94 245 196",
    shadow: "0 230 168",
  },
}

export const plugin: ReliaForgeFrontendPlugin = {
  apiVersion: "v1",
  id: "homoshell_theme",
  themes: [homoshellPc98Theme],
}

export default plugin
