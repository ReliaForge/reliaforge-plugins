/** @type {import("tailwindcss").Config} */
module.exports = {
  presets: [require("@reliaforge/plugin-sdk/tailwind-preset")],
  content: ["./src/**/*.{ts,tsx}"],
  corePlugins: {
    preflight: false,
  },
  important: '[data-rf-plugin="homoshell_theme"]',
}
