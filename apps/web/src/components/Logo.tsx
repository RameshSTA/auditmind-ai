import React from "react";

/**
 * Wordmark + icon mark.
 *
 * The mark is the decided AuditMind logo (2 Dec 2026): three thin rising
 * chevrons in #FF3621 red line-art — no cubes, no fill — with the lowercase
 * "auditmind" wordmark beside it. The red is baked into the mark; the wordmark inherits
 * `text-ink` so it repaints correctly across the light/dark theme without a second asset.
 * `LogoMark` (shield + check) is retained for compatibility; nothing in the
 * app renders it anymore.
 */
export function ChevronsMark({ size = 24 }: { size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
      aria-hidden="true"
    >
      <path
        d="M5 8 12 3.5 19 8"
        stroke="#FF3621"
        strokeWidth="2.5"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <path
        d="M5 13.5 12 9 19 13.5"
        stroke="#FF3621"
        strokeWidth="2.5"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <path
        d="M5 19 12 14.5 19 19"
        stroke="#FF3621"
        strokeWidth="2.5"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

export function LogoMark({ size = 24 }: { size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
      aria-hidden="true"
    >
      <path
        d="M12 2.5 4 5.5v5.2c0 5.1 3.4 9.4 8 10.8 4.6-1.4 8-5.7 8-10.8V5.5L12 2.5Z"
        stroke="currentColor"
        strokeWidth="1.6"
        strokeLinejoin="round"
      />
      <path
        d="M8.5 12.2 11 14.7l4.5-5"
        stroke="currentColor"
        strokeWidth="1.6"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

export function Logo({ size = 28 }: { size?: number }) {
  return (
    <span className="inline-flex items-center gap-2.5">
      <ChevronsMark size={size} />
      <span className="brand">auditmind</span>
    </span>
  );
}
