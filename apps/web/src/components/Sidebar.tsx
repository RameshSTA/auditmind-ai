"use client";

/**
 * Navigation drawer, modelled on the Gemini web app: a menu button that collapses it to an icon
 * rail, a prominent "Ask AuditMind" pill (the primary action — talk to the Copilot), then pill-shaped
 * nav items with a tonal active state. Route-aware: outside an engagement it shows Dashboard,
 * Monitoring and Settings; inside one (`/engagements/[id]/...`) it adds the per-engagement pages.
 */
import { useEffect, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { Menu } from "lucide-react";

import { Sparkle } from "@/components/Logo";
import {
  copilotNavItem,
  engagementIdFromPathname,
  GLOBAL_NAV_ITEMS,
  SETTINGS_NAV_ITEM,
  workspaceNavItems,
  type NavItem,
} from "@/lib/nav";

const COLLAPSE_KEY = "auditmind:sidebar-collapsed";

export function Sidebar() {
  const pathname = usePathname();
  const [collapsed, setCollapsed] = useState(false);
  const [hydrated, setHydrated] = useState(false);

  useEffect(() => {
    try {
      setCollapsed(window.localStorage.getItem(COLLAPSE_KEY) === "1");
    } catch {
      /* storage unavailable — default to expanded */
    }
    setHydrated(true);
  }, []);

  function toggle() {
    const next = !collapsed;
    setCollapsed(next);
    try {
      window.localStorage.setItem(COLLAPSE_KEY, next ? "1" : "0");
    } catch {
      /* non-persistent is fine */
    }
  }

  const isCollapsed = collapsed && hydrated;
  const engagementId = engagementIdFromPathname(pathname);
  const copilotItem: NavItem | null = engagementId ? copilotNavItem(engagementId) : null;
  const workspaceItems: NavItem[] = engagementId ? workspaceNavItems(engagementId) : [];

  return (
    <aside className={`sidebar${isCollapsed ? " sidebar-collapsed" : ""}`}>
      <div className="sidebar-head">
        <button
          type="button"
          onClick={toggle}
          className="sidebar-toggle"
          aria-label={isCollapsed ? "Expand menu" : "Collapse menu"}
          title={isCollapsed ? "Expand menu" : "Collapse menu"}
        >
          <Menu size={20} strokeWidth={1.75} />
        </button>
      </div>

      <Link
        href={copilotItem ? copilotItem.href : "/engagements"}
        className="sidebar-new"
        title={isCollapsed ? "Ask AuditMind" : undefined}
      >
        <Sparkle size={16} />
        {!isCollapsed ? <span>Ask AuditMind</span> : null}
      </Link>

      <nav aria-label="Primary" className="sidebar-nav">
        {GLOBAL_NAV_ITEMS.map((item) => (
          <SidebarLink key={item.key} item={item} active={item.isActive(pathname)} collapsed={isCollapsed} />
        ))}

        {copilotItem ? (
          <SidebarLink item={copilotItem} active={copilotItem.isActive(pathname)} collapsed={isCollapsed} />
        ) : null}

        {workspaceItems.length > 0 ? (
          <>
            <div className="sidebar-group-label">{isCollapsed ? "" : "Workspace"}</div>
            {workspaceItems.map((item) => (
              <SidebarLink key={item.key} item={item} active={item.isActive(pathname)} collapsed={isCollapsed} />
            ))}
          </>
        ) : null}

        <div className="flex-1" />
        <SidebarLink
          item={SETTINGS_NAV_ITEM}
          active={SETTINGS_NAV_ITEM.isActive(pathname)}
          collapsed={isCollapsed}
        />
      </nav>
    </aside>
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
      <Icon size={18} strokeWidth={1.75} aria-hidden="true" className="flex-shrink-0" />
      {!collapsed ? <span className="truncate">{item.label}</span> : null}
    </Link>
  );
}
