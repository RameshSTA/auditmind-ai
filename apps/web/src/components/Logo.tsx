import React from "react";

/**
 * Evidline logo — the name only.
 *
 * "Evid" in bold ink, "line" in regular brand blue: the wordmark is the whole logo, so there is
 * nothing to misrender and it scales cleanly. Both colours come from theme tokens (`text-ink`,
 * `text-brand`), so it repaints correctly in light and dark with no second asset. The browser
 * tab icon is a separate, plain "E" tile (`app/icon.svg`) because a favicon cannot hold a word.
 * `size` is the cap height in px (kept as a prop name for existing call sites).
 */
export function Logo({ size = 28 }: { size?: number }) {
  return (
    <span
      className="inline-flex items-baseline tracking-tight text-ink"
      style={{ fontSize: Math.round(size * 0.85), lineHeight: 1, letterSpacing: "-0.03em" }}
      aria-label="Evidline"
    >
      <span className="font-bold">Evid</span>
      <span className="font-normal text-brand">line</span>
    </span>
  );
}
