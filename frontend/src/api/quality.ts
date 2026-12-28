export const QUALITIES = [
  { value: "low", label: "Data saver (480p)" },
  { value: "standard", label: "Standard" },
  { value: "high", label: "High" },
] as const;

export type Quality = (typeof QUALITIES)[number]["value"];

const KEY = "tablo-quality";

/** The quality chosen on this device, used when the next video starts. */
export function getQuality(): Quality {
  const saved = localStorage.getItem(KEY);
  return QUALITIES.find(q => q.value === saved)?.value ?? "standard";
}

export function setQuality(quality: Quality) {
  localStorage.setItem(KEY, quality);
}
