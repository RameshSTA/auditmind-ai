"use client";

import {
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type CSSProperties,
  type ReactNode,
} from "react";

/**
 * Scroll-reveal wrapper + count-up stat.
 *
 * Reveal renders its children inside `.reveal` and adds `.reveal-visible`
 * once the element enters the viewport (IntersectionObserver, threshold
 * 0.15, disconnect after the first reveal). The first render is always
 * identical on server and client (`reveal` only — never computed from
 * the environment, or React reports a hydration mismatch); the effect
 * after mount reveals immediately when there is no observer (server
 * render, old browser) or the user asked for reduced motion, so the
 * children are never stuck at opacity:0. Without JS the content stays
 * visible too: the hidden state only applies under `html.js`, which the
 * blocking script in layout.tsx adds before first paint.
 *
 * StatCounter renders its final value on the server, then — only when the
 * observer is available and motion is allowed — counts up from zero once
 * in view. Reduced motion, no observer, or no JS all leave the final
 * value in place.
 */

const useIsoLayoutEffect =
  typeof window !== "undefined" ? useLayoutEffect : useEffect;

export function prefersReducedMotion(): boolean {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
    return false;
  }
  return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

export function supportsRevealObserver(): boolean {
  if (typeof window === "undefined") return false;
  if (typeof IntersectionObserver === "undefined") return false;
  return !prefersReducedMotion();
}

/**
 * Observe `el` once: call `onReveal` the first time it intersects, then
 * disconnect. Returns a cleanup that disconnects early. Kept separate
 * from the hook so the intersection behaviour is unit-testable with a
 * fake IntersectionObserver and a fake element — no DOM needed.
 */
export function observeOnce(el: Element, onReveal: () => void): () => void {
  const observer = new IntersectionObserver(
    (entries) => {
      for (const entry of entries) {
        if (entry.isIntersecting) {
          onReveal();
          observer.disconnect();
          break;
        }
      }
    },
    { threshold: 0.15 },
  );
  observer.observe(el);
  return () => observer.disconnect();
}

export function useReveal() {
  const ref = useRef<HTMLDivElement | null>(null);
  // Always start hidden on the first render — server and client alike —
  // so hydration matches. The effect below reveals immediately when there
  // is nothing to observe with (no IntersectionObserver, reduced motion)
  // and otherwise observes for the first intersection.
  // Never compute the initial value from the environment: on the server
  // there is no observer (so visible would be true) while on the client
  // there is (so visible would be false) — that difference is exactly
  // the React hydration mismatch this component used to cause.
  const [visible, setVisible] = useState(false);

  useEffect(() => {
    if (!supportsRevealObserver()) {
      setVisible(true);
      return;
    }
    const el = ref.current;
    if (!el) return;
    return observeOnce(el, () => setVisible(true));
  }, []);

  return { ref, visible };
}

export function Reveal({
  children,
  staggerMs = 0,
  className = "",
}: {
  children: ReactNode;
  /** Entrance delay in ms, passed through as the `--stagger` custom property. */
  staggerMs?: number;
  className?: string;
}) {
  const { ref, visible } = useReveal();
  const style = (
    staggerMs ? { "--stagger": `${staggerMs}ms` } : undefined
  ) as CSSProperties | undefined;
  return (
    <div
      ref={ref}
      className={`reveal${visible ? " reveal-visible" : ""}${className ? ` ${className}` : ""}`}
      style={style}
    >
      {children}
    </div>
  );
}

export function formatCounterValue(
  value: number,
  fractionDigits: number,
): string {
  return value.toLocaleString("en-AU", {
    minimumFractionDigits: fractionDigits,
    maximumFractionDigits: fractionDigits,
  });
}

export function StatCounter({
  value,
  fractionDigits = 0,
  prefix = "",
  suffix = "",
  label,
  durationMs = 1200,
}: {
  value: number;
  fractionDigits?: number;
  prefix?: string;
  suffix?: string;
  label: string;
  durationMs?: number;
}) {
  const ref = useRef<HTMLSpanElement | null>(null);
  const finalText = `${prefix}${formatCounterValue(value, fractionDigits)}${suffix}`;
  const [text, setText] = useState(finalText);

  useIsoLayoutEffect(() => {
    if (!supportsRevealObserver()) return;
    const el = ref.current;
    if (!el) return;
    let raf = 0;
    let started = false;
    const cleanup = observeOnce(el, () => {
      if (started) return;
      started = true;
      const start = performance.now();
      const tick = (now: number) => {
        const progress = Math.min(1, (now - start) / durationMs);
        const eased = 1 - Math.pow(1 - progress, 3);
        setText(
          `${prefix}${formatCounterValue(value * eased, fractionDigits)}${suffix}`,
        );
        if (progress < 1) {
          raf = requestAnimationFrame(tick);
        } else {
          setText(finalText);
        }
      };
      raf = requestAnimationFrame(tick);
    });
    return () => {
      cancelAnimationFrame(raf);
      cleanup();
    };
  }, [value, fractionDigits, prefix, suffix, durationMs, finalText]);

  return (
    <span ref={ref} className="stat-value" aria-label={`${finalText}: ${label}`}>
      {text}
    </span>
  );
}
