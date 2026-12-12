"use client";

/**
 * Cmd/Ctrl+K command palette — navigation, actions AND live data search (findings, documents, vendors).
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
import { ArrowRight, Building2, FileText, Flag, Search, Zap } from "lucide-react";

import { bffGet } from "@/lib/client-api";
import type { DocumentSummary, Finding, Vendor } from "@/lib/types";

import { engagementIdFromPathname, GLOBAL_NAV_ITEMS, SETTINGS_NAV_ITEM } from "@/lib/nav";
import { toggleTheme } from "@/lib/theme";
import {
  filterCommands,
  workspacePaletteCommands,
  type PaletteCommand,
} from "@/lib/workspace";

/** Tiny read-through cache (60s) for the palette's data lookups. The palette lives in the app
 * header, outside the React Query provider that wraps page content, so it keeps its own cache
 * rather than restructuring the chrome. Failures resolve to "no results", never an error. */
const READ_CACHE = new Map<string, { at: number; value: unknown }>();
const READ_TTL_MS = 60_000;

function useCachedRead<T>(path: string, enabled: boolean): { data: T | undefined; loading: boolean } {
  const [state, setState] = useState<{ path: string; data: T | undefined; loading: boolean }>({
    path,
    data: undefined,
    loading: false,
  });
  useEffect(() => {
    if (!enabled || !path) return;
    const hit = READ_CACHE.get(path);
    if (hit && Date.now() - hit.at < READ_TTL_MS) {
      setState({ path, data: hit.value as T, loading: false });
      return;
    }
    let cancelled = false;
    setState((current) => ({ ...current, path, loading: true }));
    bffGet<T>(path)
      .then((value) => {
        READ_CACHE.set(path, { at: Date.now(), value });
        if (!cancelled) setState({ path, data: value, loading: false });
      })
      .catch(() => {
        if (!cancelled) setState({ path, data: undefined, loading: false });
      });
    return () => {
      cancelled = true;
    };
  }, [path, enabled]);
  return { data: state.path === path ? state.data : undefined, loading: state.loading };
}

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

  const pageMatches = useMemo(() => filterCommands(items, query), [items, query]);

  // Real data results: findings, documents and vendors in the current engagement, matched by name.
  // Fetched only once the palette is open and the user has typed 2+ characters; the BFF reads are
  // the same ones the panels use, cached for a minute so reopening the palette is instant.
  const term = query.trim().toLowerCase();
  const searchData = open && engagementId !== null && term.length >= 2;
  const base = engagementId ? `/api/bff/engagements/${engagementId}` : "";
  const findingsQ = useCachedRead<Finding[]>(`${base}/findings`, searchData);
  const docsQ = useCachedRead<DocumentSummary[]>(`${base}/documents`, searchData);
  const vendorsQ = useCachedRead<Vendor[]>(`${base}/knowledge-graph/vendors`, searchData);
  const dataMatches: PaletteCommand[] = useMemo(() => {
    if (!searchData || !engagementId) return [];
    const root = `/engagements/${engagementId}`;
    const cap = <T,>(rows: T[] | undefined, test: (row: T) => boolean) =>
      (rows ?? []).filter(test).slice(0, 5);
    return [
      ...cap(findingsQ.data, (f) => f.title.toLowerCase().includes(term)).map((f) => ({
        id: `finding:${f.id}`,
        label: f.title,
        hint: `Finding · ${f.severity} · ${f.status}`,
        kind: "navigate" as const,
        href: `${root}/findings`,
        icon: "finding" as const,
      })),
      ...cap(docsQ.data, (d) => d.original_filename.toLowerCase().includes(term)).map((d) => ({
        id: `doc:${d.id}`,
        label: d.original_filename,
        hint: "Document",
        kind: "navigate" as const,
        href: `${root}/workspace/pipelines`,
        icon: "document" as const,
      })),
      ...cap(vendorsQ.data, (v) => v.name.toLowerCase().includes(term)).map((v) => ({
        id: `vendor:${v.id}`,
        label: v.name,
        hint: `Vendor · ${v.transaction_count} transactions`,
        kind: "navigate" as const,
        href: `${root}/knowledge-graph`,
        icon: "vendor" as const,
      })),
    ];
  }, [searchData, engagementId, term, findingsQ.data, docsQ.data, vendorsQ.data]);
  const dataLoading = searchData && (findingsQ.loading || docsQ.loading || vendorsQ.loading);
  // Data first when the user is clearly looking for something specific, pages/actions after.
  const filtered = useMemo(() => [...dataMatches, ...pageMatches], [dataMatches, pageMatches]);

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
        aria-label="Search findings, documents, vendors and pages"
      >
        <Search size={14} strokeWidth={1.75} aria-hidden="true" />
        <span className="command-trigger-label">
          Search findings, documents, vendors and pages…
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
              placeholder="Search findings, documents, vendors and pages…"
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
              aria-label="Search findings, documents, vendors and pages"
              aria-activedescendant={filtered[activeIndex] ? `command-item-${filtered[activeIndex].id}` : undefined}
              role="combobox"
              aria-expanded
              aria-controls="command-list"
            />
            <div className="command-list" id="command-list" role="listbox">
              {filtered.length === 0 ? (
                <div className="muted px-3 py-3">
                  {dataLoading ? "Searching…" : `Nothing matches “${query.trim()}”.`}
                </div>
              ) : null}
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
                  {item.icon === "finding" ? (
                    <Flag size={16} strokeWidth={1.75} aria-hidden="true" />
                  ) : item.icon === "document" ? (
                    <FileText size={16} strokeWidth={1.75} aria-hidden="true" />
                  ) : item.icon === "vendor" ? (
                    <Building2 size={16} strokeWidth={1.75} aria-hidden="true" />
                  ) : item.kind === "action" ? (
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
