"use client";

/**
 * Collapsible app sidebar — the Databricks-style labelled nav (185px, pale
 * warm off-white, group labels, 13px icon + label items).
 *
 * The nav itself comes from `@/lib/nav` (`sidebarGroups`): the 9 workspace
 * sections merged with the legacy engagement pages into one grouped nav, no
 * duplicates, every item a real route. Outside an engagement the groups are
 * just the global pages. Settings is pinned at the bottom.
 *
 * Collapse: desktop chevron in the top bar (AppChrome) dispatches the
 * toggle event this sidebar listens for; the 60px icon rail and the
 * localStorage key (`auditmind:sidebar-collapsed`) are unchanged.
 *
 * Mobile: the sidebar becomes a drawer over a dimmed scrim (AppChrome owns
 * the open state; this component takes `drawerOpen` / `onClose`). Escape
 * and scrim click close it; AppChrome returns focus to the hamburger.
 */
import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { ChevronDown, Plus } from "lucide-react";

import {
  engagementIdFromPathname,
  newMenuItems,
  SETTINGS_NAV_ITEM,
  sidebarGroups,
  type NavItem,
} from "@/lib/nav";

const COLLAPSE_KEY = "auditmind:sidebar-collapsed";

export function Sidebar({
  drawerOpen = false,
  onClose,
}: {
  drawerOpen?: boolean;
  onClose?: () => void;
} = {}) {
  const pathname = usePathname();
  const [collapsed, setCollapsed] = useState(false);
  const [hydrated, setHydrated] = useState(false);
  const [newOpen, setNewOpen] = useState(false);
  const newMenuRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    setCollapsed(window.localStorage.getItem(COLLAPSE_KEY) === "1");
    setHydrated(true);
  }, []);

  // The command palette's "Toggle sidebar" action dispatches this event —
  // the palette does not own sidebar state, so it asks instead of telling.
  // (The top bar's desktop collapse chevron dispatches the same event.)
  // Announce the collapsed state so the top bar's toggle icon can reflect it.
  useEffect(() => {
    window.dispatchEvent(new CustomEvent("auditmind:sidebar-state", { detail: { collapsed } }));
  }, [collapsed]);

  useEffect(() => {
    function onToggle() {
      setCollapsed((current) => {
        window.localStorage.setItem(COLLAPSE_KEY, current ? "0" : "1");
        return !current;
      });
    }
    window.addEventListener("auditmind:toggle-sidebar", onToggle);
    return () => window.removeEventListener("auditmind:toggle-sidebar", onToggle);
  }, []);

  // Escape or a click outside closes the New menu.
  useEffect(() => {
    if (!newOpen) return;
    function onKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") setNewOpen(false);
    }
    function onPointerDown(event: MouseEvent) {
      if (newMenuRef.current && !newMenuRef.current.contains(event.target as Node)) {
        setNewOpen(false);
      }
    }
    window.addEventListener("keydown", onKeyDown);
    document.addEventListener("mousedown", onPointerDown);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      document.removeEventListener("mousedown", onPointerDown);
    };
  }, [newOpen]);

  // Escape closes the mobile drawer; the desktop rail has no drawer to close.
  useEffect(() => {
    if (!drawerOpen || !onClose) return;
    const close = onClose;
    function onKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") close();
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [drawerOpen, onClose]);

  // Navigating closes the mobile drawer (and the New menu with it).
  useEffect(() => {
    setNewOpen(false);
    if (drawerOpen && onClose) onClose();
    // Only the route change should close the drawer — not the open state itself.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pathname]);

  const engagementId = engagementIdFromPathname(pathname);
  const groups = sidebarGroups(engagementId);
  const newItems = engagementId ? newMenuItems(engagementId) : [];
  // In the drawer the rail is always expanded — a 60px icon strip behind a
  // scrim would hide every label the drawer exists to show.
  const effectiveCollapsed = collapsed && !drawerOpen;

  return (
    <>
      {drawerOpen ? (
        <div
          className="sidebar-scrim"
          aria-hidden="true"
          onClick={onClose}
        />
      ) : null}
      <aside
        className={`sidebar${effectiveCollapsed && hydrated ? " sidebar-collapsed" : ""}${drawerOpen ? " sidebar-drawer-open" : ""}`}
        aria-label="Primary"
      >
        {engagementId ? (
          <div className="sidebar-new" ref={newMenuRef}>
            <button
              type="button"
              className="sidebar-new-button"
              aria-expanded={newOpen}
              aria-haspopup="menu"
              title={effectiveCollapsed ? "New — expand sidebar for options" : undefined}
              onClick={() => {
                // Collapsed rail: the menu has no room to open, so the first
                // click expands the rail instead of opening a hidden menu.
                if (effectiveCollapsed) {
                  window.dispatchEvent(new CustomEvent("auditmind:toggle-sidebar"));
                  return;
                }
                setNewOpen((open) => !open);
              }}
            >
              <Plus size={15} strokeWidth={2.5} aria-hidden="true" />
              {!effectiveCollapsed ? <span>New</span> : null}
              {!effectiveCollapsed ? (
                <ChevronDown
                  size={14}
                  aria-hidden="true"
                  className="sidebar-new-chevron"
                />
              ) : null}
            </button>
            {newOpen && !effectiveCollapsed ? (
              <div className="sidebar-new-menu" role="menu" aria-label="Create new">
                {newItems.map((item) => (
                  <Link
                    key={item.key}
                    href={item.href}
                    role="menuitem"
                    className="sidebar-new-item"
                    onClick={() => setNewOpen(false)}
                  >
                    <item.icon size={15} strokeWidth={1.75} aria-hidden="true" />
                    <span>{item.label}</span>
                  </Link>
                ))}
              </div>
            ) : null}
          </div>
        ) : null}

        <nav aria-label="Primary" className="sidebar-nav">
          {groups.map((group) => (
            <div key={group.label || "global"}>
              {group.label && !effectiveCollapsed ? (
                <div className="sidebar-group-label">{group.label}</div>
              ) : null}
              {group.items.map((item) => (
                <SidebarLink
                  key={item.key}
                  item={item}
                  active={item.isActive(pathname)}
                  collapsed={effectiveCollapsed}
                />
              ))}
            </div>
          ))}

          <div className="flex-1" />
          <SidebarLink
            item={SETTINGS_NAV_ITEM}
            active={SETTINGS_NAV_ITEM.isActive(pathname)}
            collapsed={effectiveCollapsed}
          />
        </nav>
      </aside>
    </>
  );
}

function SidebarLink({ item, active, collapsed }: { item: NavItem; active: boolean; collapsed: boolean }) {
  const Icon = item.icon;
  return (
    <Link
      href={item.href}
      className={`nav-item${active ? " nav-item-active" : ""}`}
      aria-current={active ? "page" : undefined}
      title={collapsed ? item.label : undefined}
    >
      <Icon size={17} strokeWidth={1.75} aria-hidden="true" />
      {!collapsed ? <span className="nav-item-label">{item.label}</span> : null}
    </Link>
  );
}
