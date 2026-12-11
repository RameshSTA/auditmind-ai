"use client";

/**
 * Workspace shell: the engagement switcher in the top bar, the page area, and
 * the resizable Ray side pane. Navigation is the sidebar only — there is no
 * open-page tab strip.
 *
 * The Ray pane is a real resizable split: a draggable divider (pointer
 * events) plus keyboard resizing (focus the divider, Left/Right arrows move
 * it 20px, clamped 280–560px), with `role="separator"` and
 * `aria-valuenow` so it is operable without a mouse. The pane is the same
 * `RayPanel` the standalone Ray page renders — one component, two
 * placements — and it only ever calls the existing Ray BFF actions.
 */
import { useCallback, useEffect, useState, type ReactNode } from "react";
import { usePathname, useRouter } from "next/navigation";
import { useQuery } from "@tanstack/react-query";

import { RayIcon } from "@/components/RayIcon";
import { RayPanel } from "@/components/RayPanel";
import { bffGet } from "@/lib/client-api";
import type { Membership } from "@/lib/types";
import {
  sectionByKey,
  sectionFromPathname,
  type WorkspaceSectionKey,
} from "@/lib/workspace";

const RAY_KEY = (engagementId: string) => `auditmind:ray-open:${engagementId}`;
const RAY_WIDTH_KEY = (engagementId: string) => `auditmind:ray-width:${engagementId}`;

const RAY_MIN_WIDTH = 280;
const RAY_MAX_WIDTH = 560;
const RAY_DEFAULT_WIDTH = 360;

export function clampRayWidth(width: number): number {
  return Math.min(RAY_MAX_WIDTH, Math.max(RAY_MIN_WIDTH, width));
}

export function WorkspaceShell({
  engagementId,
  children,
}: {
  engagementId: string;
  children: ReactNode;
}) {
  const router = useRouter();
  const pathname = usePathname();
  const [rayOpen, setRayOpen] = useState(false);
  const [rayWidth, setRayWidth] = useState(RAY_DEFAULT_WIDTH);

  const activeSection = sectionFromPathname(pathname, engagementId);
  const activeKey: WorkspaceSectionKey = activeSection ? activeSection.key : "workspace";

  // Restore Ray state after mount (localStorage is client-only).
  useEffect(() => {
    setRayOpen(window.localStorage.getItem(RAY_KEY(engagementId)) === "1");
    const storedWidth = Number(window.localStorage.getItem(RAY_WIDTH_KEY(engagementId)));
    if (Number.isFinite(storedWidth) && storedWidth > 0) {
      setRayWidth(clampRayWidth(storedWidth));
    }
  }, [engagementId]);

  const { data: memberships } = useQuery({
    queryKey: ["engagements"],
    queryFn: () => bffGet<Membership[]>("/api/bff/engagements"),
  });

  function switchEngagement(nextId: string) {
    if (nextId === engagementId) return;
    const section: WorkspaceSectionKey = activeSection ? activeSection.key : "workspace";
    router.push(sectionByKey(section).href(nextId));
  }

  function toggleRay() {
    setRayOpen((open) => {
      window.localStorage.setItem(RAY_KEY(engagementId), open ? "0" : "1");
      return !open;
    });
  }

  // The command palette's "Toggle Ray panel" action dispatches this
  // event — the palette does not own pane state, so it asks instead of
  // telling. Registered once per engagement so the handler closes over the
  // right storage key.
  useEffect(() => {
    function onToggle() {
      toggleRay();
    }
    window.addEventListener("auditmind:toggle-ray", onToggle);
    return () => window.removeEventListener("auditmind:toggle-ray", onToggle);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [engagementId]);

  const onDividerKeyDown = useCallback(
    (e: React.KeyboardEvent<HTMLDivElement>) => {
      if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
      e.preventDefault();
      setRayWidth((w) => {
        const next = clampRayWidth(w + (e.key === "ArrowRight" ? 20 : -20));
        window.localStorage.setItem(RAY_WIDTH_KEY(engagementId), String(next));
        return next;
      });
    },
    [engagementId],
  );

  const onDividerPointerDown = useCallback(
    (e: React.PointerEvent<HTMLDivElement>) => {
      e.preventDefault();
      const startX = e.clientX;
      const startWidth = rayWidth;
      let latestWidth = startWidth;
      const onMove = (move: PointerEvent) => {
        latestWidth = clampRayWidth(startWidth + (startX - move.clientX));
        setRayWidth(latestWidth);
      };
      const onUp = () => {
        window.localStorage.setItem(RAY_WIDTH_KEY(engagementId), String(latestWidth));
        window.removeEventListener("pointermove", onMove);
        window.removeEventListener("pointerup", onUp);
      };
      window.addEventListener("pointermove", onMove);
      window.addEventListener("pointerup", onUp);
    },
    [rayWidth, engagementId],
  );

  return (
    <div className="workspace-shell">
      <div className="workspace-topbar">
        <label className="workspace-switcher">
          <span className="sr-only">Switch engagement</span>
          <select
            aria-label="Switch engagement"
            value={engagementId}
            onChange={(e) => switchEngagement(e.target.value)}
          >
            {(memberships ?? []).map((m) => (
              <option key={m.engagement_id} value={m.engagement_id}>
                {m.name} — {m.role}
              </option>
            ))}
            {(!memberships || memberships.length === 0) && (
              <option value={engagementId}>Current engagement</option>
            )}
          </select>
        </label>
        <div className="flex-1" aria-hidden="true" />
        <button
          type="button"
          className={`workspace-ray-toggle${rayOpen ? " workspace-ray-toggle-active" : ""}`}
          onClick={toggleRay}
          aria-pressed={rayOpen}
          aria-label={rayOpen ? "Hide Ray panel" : "Show Ray panel"}
          title="Ray (context-aware for this page)"
        >
          <RayIcon size={16} />
          <span>Ray</span>
        </button>
      </div>
      <div className="workspace-panes">
        <div key={activeKey} className="workspace-main-pane view-enter">{children}</div>
        {rayOpen ? (
          <>
            <div
              className="workspace-divider"
              role="separator"
              aria-orientation="vertical"
              aria-label="Resize Ray panel"
              aria-valuenow={rayWidth}
              aria-valuemin={RAY_MIN_WIDTH}
              aria-valuemax={RAY_MAX_WIDTH}
              tabIndex={0}
              onKeyDown={onDividerKeyDown}
              onPointerDown={onDividerPointerDown}
            />
            <aside
              className="workspace-side-pane slide-in-right"
              style={{ width: rayWidth }}
              aria-label="Ray panel"
            >
              <RayPanel
                engagementId={engagementId}
                pageContext={
                  activeSection
                    ? `${activeSection.label} — workspace`
                    : "Workspace"
                }
              />
            </aside>
          </>
        ) : null}
      </div>
    </div>
  );
}
