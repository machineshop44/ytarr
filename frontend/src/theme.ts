import { useEffect, useState } from "react";

export type ThemeId = "forest" | "youtube" | "teal" | "dark-teal";

export const THEME_OPTIONS: { id: ThemeId; short: string; label: string; blurb: string }[] = [
  { id: "forest", short: "Forest", label: "Forest (Lidarr green)", blurb: "Dark shell with the green accent" },
  { id: "youtube", short: "YouTube", label: "YouTube red", blurb: "Scarlet accent on a charcoal shell" },
  { id: "teal", short: "Teal", label: "Teal (light)", blurb: "Teal header and gray sidebar, like current Sonarr" },
  { id: "dark-teal", short: "Dark Teal", label: "Dark Teal", blurb: "Teal accent on a deep blue-gray shell" },
];

const STORAGE_KEY = "ytarr_theme";
const CHANGE_EVENT = "ytarr:theme";

function isTheme(value: unknown): value is ThemeId {
  return THEME_OPTIONS.some((o) => o.id === value);
}

export function getStoredTheme(): ThemeId {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (isTheme(raw)) return raw;
    if (raw === "dark") return "youtube";
  } catch {
    /* ignore */
  }
  return "forest";
}

function applyFavicon(theme: ThemeId) {
  const href = `/favicon-${theme}.png`;
  const current = document.querySelector<HTMLLinkElement>('link[rel="icon"]');
  if (current?.getAttribute("href") === href) return;
  // Chrome picks up a replaced icon link more reliably than an edited one.
  const link = document.createElement("link");
  link.rel = "icon";
  link.type = "image/png";
  link.setAttribute("sizes", "64x64");
  link.href = href;
  current?.remove();
  document.head.appendChild(link);
}

export function applyTheme(theme: ThemeId) {
  document.documentElement.setAttribute("data-theme", theme);
  document.documentElement.style.colorScheme = theme === "teal" ? "light" : "dark";
  applyFavicon(theme);
  try {
    localStorage.setItem(STORAGE_KEY, theme);
  } catch {
    /* ignore */
  }
  window.dispatchEvent(new CustomEvent<ThemeId>(CHANGE_EVENT, { detail: theme }));
}

export function initTheme(): ThemeId {
  const theme = getStoredTheme();
  applyTheme(theme);
  return theme;
}

/** The active theme, kept in step across every picker on the page. */
export function useTheme(): ThemeId {
  const [theme, setTheme] = useState<ThemeId>(() => {
    const active = document.documentElement.getAttribute("data-theme");
    return isTheme(active) ? active : getStoredTheme();
  });
  useEffect(() => {
    const onChange = (e: Event) => setTheme((e as CustomEvent<ThemeId>).detail);
    window.addEventListener(CHANGE_EVENT, onChange);
    return () => window.removeEventListener(CHANGE_EVENT, onChange);
  }, []);
  return theme;
}
