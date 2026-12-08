import { derived, readable, writable } from "svelte/store";

export type Theme = "light" | "dark";
export type ThemePreference = Theme | "system";

export const THEME_PREFERENCES: ThemePreference[] = ["light", "dark", "system"];

const STORAGE_KEY = "theme";
const LIGHT_QUERY = "(prefers-color-scheme: light)";

function loadPreference(): ThemePreference {
  if (typeof window === "undefined") return "system";
  const stored = localStorage.getItem(STORAGE_KEY);
  return stored === "light" || stored === "dark" ? stored : "system";
}

export const themePreference = writable<ThemePreference>(loadPreference());

if (typeof window !== "undefined") {
  themePreference.subscribe((pref) => {
    if (pref === "system") localStorage.removeItem(STORAGE_KEY);
    else localStorage.setItem(STORAGE_KEY, pref);
  });
}

const systemTheme = readable<Theme>("dark", (set) => {
  if (typeof window === "undefined" || !window.matchMedia) return;
  const query = window.matchMedia(LIGHT_QUERY);
  const update = () => set(query.matches ? "light" : "dark");
  update();
  query.addEventListener("change", update);
  return () => query.removeEventListener("change", update);
});

export const theme = derived([themePreference, systemTheme], ([pref, system]) =>
  pref === "system" ? system : pref,
);
