import { THEME_TOKEN_KEYS } from "@reliaforge/plugin-sdk"
import { readFileSync } from "node:fs"
import path from "node:path"
import { describe, expect, it } from "vitest"
import plugin, { homoshellPc98Theme } from "./index"

const RGB_TRIPLET = /^\d{1,3} \d{1,3} \d{1,3}$/

describe("homoshell_theme plugin UI", () => {
  it("exports valid v1 theme plugin contract without routes or widgets", () => {
    expect(plugin.apiVersion).toBe("v1")
    expect(plugin.id).toBe("homoshell_theme")
    expect(plugin.routes).toBeUndefined()
    expect(plugin.overviewWidgets).toBeUndefined()
    expect(plugin.themes).toHaveLength(1)
  })

  it("validates all THEME_TOKEN_KEYS and R G B triplet values", () => {
    expect(homoshellPc98Theme.id).toBe("homoshell-pc98")
    expect(homoshellPc98Theme.cssClass).toBe("theme-homoshell-pc98")
    expect(homoshellPc98Theme.labelZh).toBeTruthy()

    const allowed = new Set<string>(THEME_TOKEN_KEYS)
    const keys = Object.keys(homoshellPc98Theme.tokens)
    expect(keys.length).toBe(THEME_TOKEN_KEYS.length)

    for (const key of keys) {
      expect(allowed.has(key)).toBe(true)
      const val = homoshellPc98Theme.tokens[key as keyof typeof homoshellPc98Theme.tokens]
      expect(val).toBeDefined()
      expect(val).toMatch(RGB_TRIPLET)
      for (const ch of val!.split(" ")) {
        const n = Number(ch)
        expect(Number.isInteger(n) && n >= 0 && n <= 255).toBe(true)
      }
    }
  })

  it("scopes all CSS overrides to [data-console-theme=\"homoshell-pc98\"]", () => {
    const css = readFileSync(path.resolve(__dirname, "./styles.css"), "utf-8")
    expect(css).toContain('[data-console-theme="homoshell-pc98"]')
    expect(css).not.toMatch(/^\s*(?:body|html|:root|\*)\s*\{/m)
  })
})
