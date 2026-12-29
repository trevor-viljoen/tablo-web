export const THEMES = [
  { value: "system", label: "Same as device" },
  { value: "light", label: "Light" },
  { value: "dark", label: "Dark" },
] as const;

export type Theme = (typeof THEMES)[number]["value"];

// index.html reads the same key before the page is drawn
const KEY = "tablo-theme";

const deviceIsLight = () => window.matchMedia("(prefers-color-scheme: light)");

// Used if the browser blocks storage, so the picker still works until the page closes
let unsaved: string | null = null;

/** The theme chosen on this device. */
export function getTheme(): Theme {
  let saved = unsaved;
  try {
    saved = localStorage.getItem(KEY) ?? unsaved;
  } catch { /* storage is blocked */ }
  return THEMES.find(t => t.value === saved)?.value ?? "system";
}

export function setTheme(theme: Theme) {
  try {
    localStorage.setItem(KEY, theme);
  } catch {
    unsaved = theme;
  }
  applyTheme();
}

function applyTheme() {
  const theme = getTheme();
  const light = theme === "light" || (theme === "system" && deviceIsLight().matches);
  document.documentElement.dataset.theme = light ? "light" : "dark";
}

/** Applies the theme, and follows the device when it changes. */
export function startTheme() {
  applyTheme();
  deviceIsLight().addEventListener("change", applyTheme);
}
