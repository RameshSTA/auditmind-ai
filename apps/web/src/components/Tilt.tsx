"use client";

import { useRef, type ReactNode } from "react";

/**
 * Pointer-driven 3D tilt: the children rotate a few degrees toward the cursor inside a CSS
 * perspective scene, and settle back on leave. Pure presentation — it sets two CSS variables
 * (--rx / --ry) that the `.lp2-tilt` rule in globals.css turns into a transform, so layers inside
 * can sit at different translateZ depths and parallax against each other. Skipped entirely for
 * reduced-motion users and touch input (no hover, so it would only ever be a stuck angle).
 */
export function Tilt({ children, max = 9 }: { children: ReactNode; max?: number }) {
  const ref = useRef<HTMLDivElement>(null);

  function onMove(event: React.PointerEvent<HTMLDivElement>) {
    const el = ref.current;
    if (!el || event.pointerType === "touch") return;
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const box = el.getBoundingClientRect();
    const px = (event.clientX - box.left) / box.width - 0.5;
    const py = (event.clientY - box.top) / box.height - 0.5;
    el.style.setProperty("--ry", `${(px * max * 2).toFixed(2)}deg`);
    el.style.setProperty("--rx", `${(-py * max * 2).toFixed(2)}deg`);
  }

  function reset() {
    ref.current?.style.setProperty("--rx", "0deg");
    ref.current?.style.setProperty("--ry", "0deg");
  }

  return (
    <div className="lp2-scene" onPointerMove={onMove} onPointerLeave={reset}>
      <div ref={ref} className="lp2-tilt">
        {children}
      </div>
    </div>
  );
}
