import { useId } from "react";

/**
 * Brand marks.
 *
 * - `LogoMark`: a shield (assurance) with a checkmark (a finding that has been signed off, not just
 *   flagged), filled with the AI gradient — the "confirmed, not just asserted" idea the sign-off
 *   gate enforces throughout the product.
 * - `Sparkle`: the four-point AI mark used wherever the model is speaking or working (Copilot
 *   avatar, greeting, thinking state). It is deliberately the only place the gradient appears in
 *   running UI, so "gradient" always means "this came from AI and still needs a human".
 */
function GradientDefs({ id }: { id: string }) {
  return (
    <defs>
      <linearGradient id={id} x1="0" y1="0" x2="24" y2="24" gradientUnits="userSpaceOnUse">
        <stop offset="0" stopColor="#4285F4" />
        <stop offset="0.55" stopColor="#9B72CB" />
        <stop offset="1" stopColor="#D96570" />
      </linearGradient>
    </defs>
  );
}

export function LogoMark({ size = 24 }: { size?: number }) {
  const id = useId();
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <GradientDefs id={id} />
      <path
        d="M12 1.8 3.6 5v5.7c0 5.5 3.6 10.1 8.4 11.5 4.8-1.4 8.4-6 8.4-11.5V5L12 1.8Z"
        fill={`url(#${id})`}
      />
      <path
        d="M8.2 12.1 10.9 14.8 15.9 9.3"
        stroke="#fff"
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

export function Sparkle({ size = 24, thinking = false }: { size?: number; thinking?: boolean }) {
  const id = useId();
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      aria-hidden="true"
      className={`ai-sparkle${thinking ? " ai-sparkle-thinking" : ""}`}
    >
      <GradientDefs id={id} />
      <path
        d="M12 0c.6 6.4 5.6 11.4 12 12-6.4.6-11.4 5.6-12 12-.6-6.4-5.6-11.4-12-12C6.4 11.4 11.4 6.4 12 0Z"
        fill={`url(#${id})`}
      />
    </svg>
  );
}

export function Logo({ size = 26 }: { size?: number }) {
  return (
    <span className="inline-flex items-center gap-2">
      <LogoMark size={size} />
      <span className="brand">AuditMind</span>
      <span className="brand-badge">AI</span>
    </span>
  );
}
