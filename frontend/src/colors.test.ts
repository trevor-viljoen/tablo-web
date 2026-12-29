import { expect, it } from "vitest"

// The video player is left out: it stays dark in every theme.
const sources = import.meta.glob(["./**/*.tsx", "!./**/*.test.tsx", "!./components/VideoPlayer.tsx"], {
  query: "?raw", import: "default", eager: true,
}) as Record<string, string>

const palette = "white|black|(?:slate|gray|zinc|neutral|stone|red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose)-\\d+"
const fixedColor = new RegExp(
  `\\b(?:bg|text|border(?:-[trblxy])?|ring|shadow|placeholder|from|via|to|fill|stroke|divide|outline|accent|caret|decoration)-(?:${palette})\\b|#[0-9a-f]{6}\\b|\\brgba?\\(\\s*\\d|\\bhsla?\\(\\s*\\d`,
  "gi",
)

it("components only use the named colors from tailwind.config.js", () => {
  expect(Object.keys(sources).length).toBeGreaterThan(5)
  const found = Object.entries(sources).flatMap(([file, text]) =>
    (text.match(fixedColor) ?? []).map((color) => `${file}: ${color}`))
  expect(found).toEqual([])
})
