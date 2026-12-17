export type ThemeId = "forest" | "youtube" | "teal";

export const THEME_OPTIONS: { id: ThemeId; label: string; blurb: string }[] = [
  { id: "forest", label: "Forest (Lidarr green)", blurb: "Dark shell with the green accent" },
  { id: "youtube", label: "YouTube red", blurb: "Scarlet accent on a charcoal shell" },
  { id: "teal", label: "Teal", blurb: "Teal header and gray sidebar, like current Sonarr" },
];

const STORAGE_KEY = "ytarr_theme";

export function getStoredTheme(): ThemeId {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (raw === "youtube" || raw === "dark") return "youtube";
    if (raw === "teal") return "teal";
    if (raw === "forest" || raw === "light") return "forest";
  } catch {
    /* ignore */
  }
  return "forest";
}

export function applyTheme(theme: ThemeId) {
  document.documentElement.setAttribute("data-theme", theme);
  try {
    localStorage.setItem(STORAGE_KEY, theme);
  } catch {
    /* ignore */
  }
}

export function initTheme(): ThemeId {
  const theme = getStoredTheme();
  applyTheme(theme);
  return theme;
}
