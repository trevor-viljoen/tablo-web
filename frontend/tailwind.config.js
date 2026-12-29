// Colors are named by what they're for. Their values are in src/index.css, one
// set per theme. "alpha" ones take an opacity, such as bg-accent/15.
const alpha = (name) => `rgb(var(--${name}) / <alpha-value>)`
const fixed = (name) => `rgb(var(--${name}))`

/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        surface: {
          DEFAULT: alpha("surface"),
          raised: alpha("surface-raised"),
          overlay: alpha("surface-overlay"),
        },
        // Text and icons, from most to least prominent
        content: {
          DEFAULT: alpha("content"),
          secondary: fixed("content-secondary"),
          tertiary: fixed("content-tertiary"),
          muted: fixed("content-muted"),
          faint: fixed("content-faint"),
          ghost: fixed("content-ghost"),
        },
        // Buttons, fields and tracks that sit on a surface
        fill: { DEFAULT: fixed("fill"), strong: fixed("fill-strong") },
        // Borders and dividers
        line: {
          DEFAULT: fixed("line"),
          card: fixed("line-card"),
          strong: fixed("line-strong"),
          hover: fixed("line-hover"),
        },
        accent: { DEFAULT: alpha("accent"), content: alpha("accent-content") },
        danger: { DEFAULT: alpha("danger"), fill: alpha("danger-fill") },
        live: alpha("live"),
        // Recessed areas behind logos and pictures
        well: alpha("well"),
        shade: alpha("shade"),
        // Labels on top of pictures
        scrim: { DEFAULT: alpha("scrim"), content: alpha("scrim-content") },
      },
      fontFamily: {
        sans: ["Inter", "system-ui", "sans-serif"],
      },
    },
  },
  plugins: [],
}
