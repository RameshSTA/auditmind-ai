"use client";

/**
 * Cmd/Ctrl+K command palette — navigation AND actions (Phase 1).
 *
 * Navigation commands come from `@/lib/workspace` (the same 9 sections +
 * Ray the sidebar and the tab strip read) plus the global pages; action
 * commands run real handlers — theme toggle, sidebar toggle, Ray panel
 * toggle, new investigation, run risk scan — not just navigation. Cross-
 * component actions (sidebar, Ray pane) are dispatched as window events
 * the owning component listens for, because the palette does not own that
 * state and must not duplicate it.
 */
import { useEffect, useMemo, useRef, useState } from "react";
import { usePathname, useRouter } from "next/navigation";
import { ArrowRight, Search, Zap } from "lucide-react";

import { engagementIdFromPathname, GLOBAL_NAV_ITEMS, SETTINGS_NAV_ITEM } from "@/lib/nav";
import { toggleTheme } from "@/lib/theme";
import {
  filterCommands,
  workspacePaletteCommands,
  type PaletteCommand,
} from "@/lib/workspace";

/** Events the palette dispatches for actions owned by other components. */
export const TOGGLE_SIDEBAR_EVENT = "auditmind:toggle-sidebar";
export const TOGGLE_RAY_EVENT = "auditmind:toggle-ray";

export function CommandPalette() {
  const router = useRouter();
  const pathname = usePathname();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);

  // Closing the palette returns focus to the trigger that opened it.
  const wasOpenRef = useRef(false);
  useEffect(() => {
    if (!open && wasOpenRef.current) triggerRef.current?.focus();
    wasOpenRef.current = open;
  }, [open ]);

  const engagementId = engagementIdFromPathname(pathname);
  const items: PaletteCommand[] = useMemo(() => {
    const global: PaletteCommand[] = [
      ...GLOBAL_NAV_ITEMS.map((item) => ({
        id: `go:global-${item.key}`,
        label: item.label,
        hint: "Go to page",
        kind: "navigate" as const,
        href: item.href,
      })),
      {
        id: "go:settings",
        label: SETTINGS_NAV_ITEM.label,
        hint: "Appearance and account settings",
        kind: "navigate",
        href: SETTINGS_NAV_ITEM.href,
      },
    ];
    const workspace = engagementId ? workspacePaletteCommands(engagementId) : [];
    return [...workspace, ...global];
  }, [engagementId]);

  const filtered = useMemo(() => filterCommands(items, query), [items, query]);

  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      // Ctrl/Cmd+K or Ctrl/Cmd+P — P is the print shortcut in most browsers,
      // so it must be prevented here like K is.
      if (
        (e.metaKey || e.ctrlKey) &&
        (e.key.toLowerCase() === "k" || e.key.toLowerCase() === "p")
      ) {
        e.preventDefault();
        setOpen((v) => !v);
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  useEffect(() => {
    if (!open) return;
    setQuery("");
    setActiveIndex(0);
    const frame = requestAnimationFrame(() => inputRef.current?.focus());
    return () => cancelAnimationFrame(frame);
  }, [open ]);

  function run(command: PaletteCommand) {
    setOpen(false);
    if (command.kind === "navigate" && command.href) {
      router.push(command.href);
      return;
    }
    switch (command.action) {
      case "toggle-theme":
        toggleTheme();
        break;
      case "toggle-sidebar":
        window.dispatchEvent(new CustomEvent(TOGGLE_SIDEBAR_EVENT));
        break;
      case "toggle-ray":
        window.dispatchEvent(new CustomEvent(TOGGLE_RAY_EVENT));
        break;
      case "new-investigation":
        if (engagementId) router.push(`/engagements/${engagementId}/workspace/investigations`);
        break;
      case "run-risk-scan":
        if (engagementId) router.push(`/engagements/${engagementId}/risk`);
        break;
      default:
        break;
    }
  }

  return (
    <>
      <button
        type="button"
        ref={triggerRef}
        className="command-trigger"
        onClick={() => setOpen(true)}
        aria-label="Search data, notebooks, recents, and more"
      >
        <Search size={14} strokeWidth={1.75} aria-hidden="true" />
        <span className="command-trigger-label">
          Search data, notebooks, recents, and more...
        </span>
        <span className="kbd">Ctrl K</span>
      </button>

      {open ? (
        <div className="dialog-overlay" onClick={() => setOpen(false)}>
          <div
            className="command-palette fade-in"
            role="dialog"
            aria-modal="true"
            aria-label="Command palette"
            onClick={(e) => e.stopPropagation()}
          >
            <input
              ref={inputRef}
              className="command-input"
              placeholder="Search data, notebooks, recents, and more..."
              value={query}
              onChange={(e) => {
                setQuery(e.target.value);
                setActiveIndex(0);
              }}
              onKeyDown={(e) => {
                if (e.key === "ArrowDown") {
                  e.preventDefault();
                  setActiveIndex((i) => Math.min(i + 1, filtered.length - 1));
                } else if (e.key === "ArrowUp") {
                  e.preventDefault();
                  setActiveIndex((i) => Math.max(i - 1, 0));
                } else if (e.key === "Enter") {
                  e.preventDefault();
                  const item = filtered[activeIndex];
                  if (item) run(item);
                } else if (e.key === "Escape") {
                  setOpen(false);
                }
              }}
              aria-label="Search pages and actions"
              aria-activedescendant={filtered[activeIndex] ? `command-item-${filtered[activeIndex].id}` : undefined}
              role="combobox"
              aria-expanded
              aria-controls="command-list"
            />
            <div className="command-list" id="command-list" role="listbox">
              {filtered.length === 0 ? <div className="muted px-3 py-3">No matching page or action.</div> : null}
              {filtered.map((item, index) => (
                <button
                  type="button"
                  id={`command-item-${item.id}`}
                  key={item.id}
                  role="option"
                  aria-selected={index === activeIndex}
                  className={`command-item${index === activeIndex ? " command-item-active" : ""}`}
                  onMouseEnter={() => setActiveIndex(index)}
                  onClick={() => run(item)}
                >
                  {item.kind === "action" ? (
                    <Zap size={16} strokeWidth={1.75} aria-hidden="true" />
                  ) : (
                    <ArrowRight size={16} strokeWidth={1.75} aria-hidden="true" />
                  )}
                  <span>{item.label}</span>
                  <span className="muted ml-auto text-xs">{item.hint}</span>
                </button>
              ))}
            </div>
          </div>
        </div>
      ) : null}
    </>
  );
}
