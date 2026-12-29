import { describe, expect, it } from "vitest"
import css from "./index.css?raw"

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

it("no text is smaller than 12px", () => {
  const found = Object.entries(sources).flatMap(([file, text]) =>
    (text.match(/\btext-\[\d+px\]/g) ?? []).filter((c) => parseInt(c.slice(6)) < 12).map((c) => `${file}: ${c}`))
  expect(found).toEqual([])
})

type Color = { rgb: number[]; alpha: number }

function readTheme(selector: string): Record<string, Color> {
  const start = css.indexOf(`${selector} {`)
  expect(start, selector).toBeGreaterThan(-1)
  const block = css.slice(start, css.indexOf("}", start))
  return Object.fromEntries([...block.matchAll(/--([\w-]+): (\d+) (\d+) (\d+)(?: \/ ([\d.]+))?;/g)].map(
    ([, name, r, g, b, alpha]) => [name, { rgb: [+r, +g, +b], alpha: alpha ? +alpha : 1 }]))
}

const over = (top: Color, below: number[], alpha = top.alpha) =>
  top.rgb.map((value, i) => value * alpha + below[i] * (1 - alpha))

function luminance(rgb: number[]) {
  const [r, g, b] = rgb.map((v) => v / 255).map((v) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4))
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

function contrast(top: Color, below: number[]) {
  const [light, dark] = [luminance(over(top, below)), luminance(below)].sort((a, b) => b - a)
  return (light + 0.05) / (dark + 0.05)
}

const dark = readTheme(":root, .theme-dark")
const light = readTheme(':root[data-theme="light"]')

it("the light theme sets every color", () => {
  expect(Object.keys(light)).toEqual(Object.keys(dark))
})

describe.each([["dark", dark], ["light", light]])("contrast in the %s theme", (_, theme) => {
  const surfaces = ["surface", "surface-raised", "surface-overlay"].map((name) => theme[name].rgb)
  const backgrounds = surfaces.flatMap((s) => [s, over(theme.fill, s), over(theme["fill-strong"], s)])
  const tinted = surfaces.map((s) => over(theme.accent, s, 0.15))
  const lowest = (name: string, on: number[][]) => Math.min(...on.map((b) => contrast(theme[name], b)))

  it.each(["content", "content-secondary", "content-muted", "danger"])("%s is readable", (name) => {
    expect(lowest(name, backgrounds)).toBeGreaterThanOrEqual(4.5)
  })

  it("accent text is readable, also on its own tint", () => {
    expect(lowest("accent", [...backgrounds, ...tinted])).toBeGreaterThanOrEqual(4.5)
  })

  it("labels on accent buttons are readable", () => {
    expect(lowest("accent-content", [theme["accent-fill"].rgb, theme["accent-fill-end"].rgb])).toBeGreaterThanOrEqual(4.5)
  })

  it("field outlines and the live marker stand out", () => {
    expect(lowest("line-control", surfaces)).toBeGreaterThanOrEqual(3)
    expect(lowest("live", backgrounds)).toBeGreaterThanOrEqual(3)
  })
})
