/**
 * Theme preference — the one client-side setting (see SettingsPanel's own
 * docstring for why it lives in localStorage, not a backend store). Kept in
 * this module (not inside SettingsPanel) so the command palette's
 * "Toggle light / dark theme" action applies the exact same preference the
 * Settings page writes — one implementation, two callers.
 *
 * Three preferences: "system" follows the OS (and live-follows it when the
 * OS changes), "light" / "dark" pin the app. Only the resolved light/dark
 * ever lands on <html> as data-theme — "system" itself is never written
 * there, so CSS only ever sees the two themes it defines.
 */
export type Theme = "system" | "light" | "dark";

/** The theme the app actually renders — what data-theme on <html> holds. */
export type ResolvedTheme = "light" | "dark";

export const THEME_KEY = "auditmind:theme";

/** Dispatched by applyTheme so every theme control (the Settings segmented
 * control, the palette toggle) stays in sync without polling. */
export const THEME_CHANGE_EVENT = "auditmind:theme-change";

export function getStoredTheme(): Theme {
  try {
    const stored = window.localStorage.getItem(THEME_KEY);
    if (stored === "system" || stored === "light" || stored === "dark") {
      return stored;
    }
    return "light";
  } catch {
    return "light";
  }
}

/** Resolves a preference to the theme the app actually renders. "system"
 * reads the OS preference at call time — callers that need to live-follow
 * OS changes re-resolve on the matchMedia change event. */
export function resolveTheme(theme: Theme): ResolvedTheme {
  if (theme !== "system") return theme;
  try {
    return window.matchMedia("(prefers-color-scheme: dark)").matches
      ? "dark"
      : "light";
  } catch {
    return "light";
  }
}

export function applyTheme(theme: Theme): void {
  if (resolveTheme(theme) === "dark") {
    document.documentElement.setAttribute("data-theme", "dark");
  } else {
    document.documentElement.removeAttribute("data-theme");
  }
  try {
    window.localStorage.setItem(THEME_KEY, theme);
  } catch {
    // Private mode / storage blocked: the theme still applies to this page.
  }
  window.dispatchEvent(
    new CustomEvent(THEME_CHANGE_EVENT, {
      detail: { theme, resolved: resolveTheme(theme) },
    }),
  );
}

/** Flips the stored theme and applies it immediately. Returns the new theme.
 * A "system" preference resolves first, then pins the opposite — the toggle
 * is an explicit choice, so it never leaves the preference on "system". */
export function toggleTheme(): Theme {
  const next: Theme =
    resolveTheme(getStoredTheme()) === "dark" ? "light" : "dark";
  applyTheme(next);
  return next;
}
