"use client";

/**
 * Settings — a real, client-side preference (theme), not a placeholder screen. There is no
 * backend user-preferences store, so this is deliberately the one kind of setting that's honest
 * to build without one: it changes nothing anyone else can see, persists to this browser only
 * (localStorage), and the toggle takes effect on the whole already-rendered app immediately by
 * flipping `data-theme` on <html> — every color in globals.css is a CSS custom property that
 * responds to it, not just this page.
 *
 * Three-way segmented control: System follows the OS (and live-follows it when the OS flips),
 * Light / Dark pin the app. The control stays in sync with the command palette's theme toggle —
 * both write through `@/lib/theme`, which dispatches a change event this panel listens for.
 */
import { useEffect, useState } from "react";

import {
  applyTheme,
  getStoredTheme,
  resolveTheme,
  THEME_CHANGE_EVENT,
  type Theme,
} from "@/lib/theme";

const THEME_OPTIONS: { value: Theme; label: string }[] = [
  { value: "system", label: "System" },
  { value: "light", label: "Light" },
  { value: "dark", label: "Dark" },
];

export function SettingsPanel() {
  const [theme, setTheme] = useState<Theme>("light");
  const [hydrated, setHydrated] = useState(false);
  // The theme the app actually renders right now. Kept in state, never
  // computed during render: resolving "system" reads matchMedia, which
  // differs between server and client and would mismatch hydration.
  const [resolved, setResolved] = useState<"light" | "dark">("light");

  useEffect(() => {
    // Apply the stored preference on mount — the blocking script in
    // layout.tsx only knows "dark", so a stored "system" preference (dark
    // OS) resolves here, on first render.
    const stored = getStoredTheme();
    applyTheme(stored);
    setTheme(stored);
    setResolved(resolveTheme(stored));
    setHydrated(true);
  }, []);

  // Stay in sync with the other theme control (the palette's toggle action):
  // it writes through the same lib/theme module, which dispatches this event.
  useEffect(() => {
    function onThemeChange(event: Event) {
      const detail = (
        event as CustomEvent<{
          theme?: Theme;
          resolved?: "light" | "dark";
        }>
      ).detail;
      if (detail?.theme) {
        setTheme(detail.theme);
        if (detail.resolved) setResolved(detail.resolved);
      }
    }
    window.addEventListener(THEME_CHANGE_EVENT, onThemeChange);
    return () => window.removeEventListener(THEME_CHANGE_EVENT, onThemeChange);
  }, []);

  // "system" live-follows the OS: re-resolve whenever the OS preference flips.
  useEffect(() => {
    if (theme !== "system") return;
    const media = window.matchMedia("(prefers-color-scheme: dark)");
    function onChange() {
      applyTheme("system");
      setResolved(resolveTheme("system"));
    }
    media.addEventListener("change", onChange);
    return () => media.removeEventListener("change", onChange);
  }, [theme]);

  function choose(next: Theme) {
    setTheme(next);
    setResolved(resolveTheme(next));
    applyTheme(next);
  }

  return (
    <section>
      <h2>Appearance</h2>
      <p className="lede mt-1">
        Applies immediately and is remembered on this device only — there is no
        account-level preferences store yet, so this doesn&apos;t follow you to another browser.
        System follows your operating system&apos;s light/dark setting.
      </p>
      <div className="card mt-4 max-w-[420px]">
        <div className="kicker mb-2.5">Theme</div>
        <div className="flex gap-2.5" role="group" aria-label="Theme">
          {THEME_OPTIONS.map((option) => (
            <button
              key={option.value}
              type="button"
              className={
                theme === option.value && hydrated ? "btn btn-primary" : "btn"
              }
              aria-pressed={theme === option.value && hydrated}
              onClick={() => choose(option.value)}
            >
              {option.label}
            </button>
          ))}
        </div>
        <p className="muted mt-3 text-xs">
          {theme === "system"
            ? `Following your system setting — currently ${resolved}.`
            : theme === "dark"
              ? "Dark theme is on."
              : "Light theme is on."}
        </p>
      </div>
    </section>
  );
}
