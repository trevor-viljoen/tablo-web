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
          muted: fixed("content-muted"),
        },
        // Buttons, fields and tracks that sit on a surface
        fill: { DEFAULT: fixed("fill"), strong: fixed("fill-strong") },
        // Borders and dividers
        line: {
          DEFAULT: fixed("line"),
          card: fixed("line-card"),
          strong: fixed("line-strong"),
          // Outlines of fields, which need 3:1 contrast
          control: fixed("line-control"),
        },
        // "accent" is for text and marks, "accent-fill" goes behind white labels
        accent: { DEFAULT: alpha("accent"), fill: alpha("accent-fill"), content: alpha("accent-content") },
        danger: alpha("danger"),
        live: alpha("live"),
        shade: fixed("shade"),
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
