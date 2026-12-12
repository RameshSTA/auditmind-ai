import React from "react";

/**
 * Ray's logo — a bold red (#FF3621) rounded-square tile with a clean white
 * capital R and one bright yellow (#FFD60A) ray beam shooting up-right from
 * the top-right of the R. A small inline SVG so the same mark renders in the
 * panel header, the workspace toggle button, the sidebar nav, and the
 * assistant avatar — no image asset to fetch or keep in sync.
 *
 * Props deliberately mirror the lucide icons it stands in for (`size`,
 * `strokeWidth`, `className`, `aria-hidden`) so it can be used anywhere a
 * lucide icon is expected; `strokeWidth` is accepted and ignored — the mark
 * is filled, not stroked.
 */
export function RayIcon({
  size = 20,
  className,
  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  strokeWidth,
  "aria-hidden": ariaHidden = true,
  title,
}: {
  size?: number | string;
  className?: string;
  strokeWidth?: number | string;
  "aria-hidden"?: boolean | "true" | "false";
  title?: string;
}) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 32 32"
      className={className}
      aria-hidden={ariaHidden}
      role={title ? "img" : undefined}
      aria-label={title}
      focusable="false"
    >
      <rect width="32" height="32" rx="8" fill="#FF3621" />
      <text
        x="15"
        y="23"
        textAnchor="middle"
        fontSize="19"
        fontWeight="800"
        fill="#FFFFFF"
        fontFamily="inherit"
      >
        R
      </text>
      {/* One beam, up-right from the R's top-right corner. */}
      <rect
        x="20"
        y="4.8"
        width="9"
        height="3.4"
        rx="1.7"
        fill="#FFD60A"
        transform="rotate(-45 24.5 6.5)"
      />
    </svg>
  );
}
