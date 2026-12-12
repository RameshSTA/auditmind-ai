"use client";

import type { ReactNode } from "react";
import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { Menu, PanelLeftClose, PanelLeftOpen } from "lucide-react";

import { Providers } from "@/app/providers";
import { Avatar } from "@/components/ui";
import { CommandPalette, TOGGLE_RAY_EVENT } from "@/components/CommandPalette";
import { Footer } from "@/components/Footer";
import { Logo } from "@/components/Logo";
import { PageTransition } from "@/components/PageTransition";
import { RayIcon } from "@/components/RayIcon";
import { RayPanel } from "@/components/RayPanel";
import { Sidebar } from "@/components/Sidebar";
import { engagementIdFromPathname } from "@/lib/nav";
import { firstName } from "@/lib/login-flow";
import { legacyRayContext } from "@/lib/ray-context";
import {
  applyTheme,
  getStoredTheme,
  THEME_CHANGE_EVENT,
} from "@/lib/theme";
import type { DevPersona } from "@/server/dev-auth";

/**
 * The app chrome — Databricks-style top bar + sidebar + fluid content.
 *
 * Top bar (40px, white, hairline bottom border): sidebar toggle (hamburger
 * on phone, collapse chevron on desktop), the rising-chevrons logo with the
 * lowercase "Evidline" wordmark (home when signed out, the engagements
 * list when signed in), the command-palette search trigger in the centre,
 * then the Ray toggle on legacy engagement pages and the avatar menu.
 * On phone the header collapses to hamburger + logo + search icon + avatar.
 *
 * "Skip to content" is the first control, targeting <main>. The main row is
 * sidebar + fluid content; inside an engagement the content is FLUSH
 * (`workspace-page` scopes the page padding away — see globals.css) because
 * the workspace shell owns its own spacing. The landing page keeps its own
 * container: only engagement routes get `workspace-page`.
 *
 * No footer inside the workspace — the footer stays only on the public
 * pages (landing, privacy, terms). The login screen is the one route
 * without chrome at all.
 *
 * Avatar menu: the signed-in person's name + role (the session persona
 * carries no email address, so none is invented), Settings, Privacy policy,
 * Send feedback (opens a new issue on the project's own repository — the
 * one feedback channel that exists), and Sign out (the real logout POST).
 */
export function AppChrome({
  persona,
  children,
}: {
  persona: DevPersona | null;
  children: ReactNode;
}) {
  const pathname = usePathname();
  // Ray on the legacy engagement section pages: the workspace shell owns
  // the Ray toggle on `/engagements/[id]` and `/workspace/*`, and the
  // standalone `/ray` page is Ray itself — everywhere else in an
  // engagement (the thirteen section pages below) this chrome supplies the
  // top-bar button and the slide-over, with the section as page context.
  // Without this, those pages had only a sidebar link to the standalone
  // page (no context) and a palette action nothing listened to.
  const legacyRay = legacyRayContext(pathname);
  const [rayOpen, setRayOpen] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  // Mirrors the sidebar's collapsed state (it owns it and announces changes) so the toggle can
  // show the action it will perform: "close" while open, "open" while collapsed.
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const menuRef = useRef<HTMLDivElement>(null);
  const hamburgerRef = useRef<HTMLButtonElement>(null);
  const avatarButtonRef = useRef<HTMLButtonElement>(null);
  const rayToggleRef = useRef<HTMLButtonElement>(null);

  const inEngagement = engagementIdFromPathname(pathname) !== null;
  const isPublicPage =
    pathname === "/" || pathname === "/privacy" || pathname === "/terms";

  useEffect(() => {
    const onState = (event: Event) =>
      setSidebarCollapsed(Boolean((event as CustomEvent<{ collapsed: boolean }>).detail?.collapsed));
    window.addEventListener("auditmind:sidebar-state", onState);
    return () => window.removeEventListener("auditmind:sidebar-state", onState);
  }, []);

  // Navigating away closes the slide-over, the avatar menu, and the mobile
  // drawer; the context belongs to the page it was opened from, not the next one.
  useEffect(() => {
    setRayOpen(false);
    setMenuOpen(false);
    setDrawerOpen(false);
  }, [pathname]);

  // The command palette's "toggle Ray" action dispatches this event; the
  // workspace shell listens for it on workspace pages, this chrome on the
  // legacy section pages — so the action works everywhere Ray exists.
  useEffect(() => {
    if (!legacyRay) return;
    const onToggle = () => setRayOpen((open) => !open);
    window.addEventListener(TOGGLE_RAY_EVENT, onToggle);
    return () => window.removeEventListener(TOGGLE_RAY_EVENT, onToggle);
  }, [legacyRay]);

  // "system" follows the OS on every page, not only while Settings is
  // mounted: re-apply whenever the OS preference flips or the stored
  // preference changes. Guarded against the event applyTheme dispatches —
  // sync only calls it when the resolved theme actually differs.
  useEffect(() => {
    function sync() {
      if (getStoredTheme() !== "system") return;
      const dark = window.matchMedia("(prefers-color-scheme: dark)").matches;
      const current = document.documentElement.getAttribute("data-theme");
      if ((dark && current !== "dark") || (!dark && current !== null)) {
        applyTheme("system");
      }
    }
    sync();
    const media = window.matchMedia("(prefers-color-scheme: dark)");
    media.addEventListener("change", sync);
    window.addEventListener(THEME_CHANGE_EVENT, sync);
    return () => {
      media.removeEventListener("change", sync);
      window.removeEventListener(THEME_CHANGE_EVENT, sync);
    };
  }, []);

  // Escape closes the slide-over, the same as the command palette.
  useEffect(() => {
    if (!rayOpen) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setRayOpen(false);
        rayToggleRef.current?.focus();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [rayOpen]);

  // Escape closes the avatar menu; a click outside it does too. Either
  // way focus returns to the avatar button that opened it.
  useEffect(() => {
    if (!menuOpen) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setMenuOpen(false);
        avatarButtonRef.current?.focus();
      }
    };
    const onPointerDown = (event: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(event.target as Node)) {
        setMenuOpen(false);
        avatarButtonRef.current?.focus();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    document.addEventListener("mousedown", onPointerDown);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      document.removeEventListener("mousedown", onPointerDown);
    };
  }, [menuOpen]);

  // Closing the mobile drawer returns focus to the hamburger that opened it.
  const closeDrawer = useCallback(() => {
    setDrawerOpen(false);
    hamburgerRef.current?.focus();
  }, []);

  if (pathname === "/login") {
    return (
      <div className="login-screen">
        <Providers>
          <PageTransition>{children}</PageTransition>
        </Providers>
      </div>
    );
  }

  return (
    <>
      <a href="#main-content" className="skip-link">
        Skip to content
      </a>
      <header className="topbar">
        <div className="shell">
          {persona ? (
            <>
              <button
                type="button"
                ref={hamburgerRef}
                className="topbar-menu-btn"
                aria-label={drawerOpen ? "Close navigation menu" : "Open navigation menu"}
                aria-expanded={drawerOpen}
                onClick={() => setDrawerOpen((open) => !open)}
              >
                <Menu size={20} strokeWidth={1.75} aria-hidden="true" />
              </button>
              <button
                type="button"
                className="topbar-collapse-btn"
                aria-label={sidebarCollapsed ? "Expand sidebar" : "Collapse sidebar"}
                title={sidebarCollapsed ? "Expand sidebar" : "Collapse sidebar"}
                onClick={() =>
                  window.dispatchEvent(new CustomEvent("auditmind:toggle-sidebar"))
                }
              >
                {sidebarCollapsed ? (
                  <PanelLeftOpen size={20} strokeWidth={1.75} aria-hidden="true" />
                ) : (
                  <PanelLeftClose size={20} strokeWidth={1.75} aria-hidden="true" />
                )}
              </button>
            </>
          ) : null}
          <Link href={persona ? "/engagements" : "/"} aria-label="Evidline home" className="ml-1">
            <Logo size={34} />
          </Link>
          {persona ? <CommandPalette /> : null}
          {!persona && pathname === "/" ? (
            <nav className="public-nav" aria-label="Sections">
              <a href="#product">Product</a>
              <a href="#how">How it works</a>
              <a href="#security">Security</a>
            </nav>
          ) : null}
          <div className="flex-1" />
          {persona && legacyRay ? (
            <button
              type="button"
              ref={rayToggleRef}
              className={`workspace-ray-toggle${rayOpen ? " workspace-ray-toggle-active" : ""}`}
              onClick={() => setRayOpen((open) => !open)}
              aria-pressed={rayOpen}
              aria-label={rayOpen ? "Hide Ray panel" : "Show Ray panel"}
              title="Ray (context-aware for this page)"
            >
              <RayIcon size={20} />
              <span>Ray</span>
            </button>
          ) : null}
          {persona ? (
            <div className="avatar-menu-wrap" ref={menuRef}>
              <button
                type="button"
                ref={avatarButtonRef}
                className="avatar-menu-button"
                aria-haspopup="menu"
                aria-expanded={menuOpen}
                aria-label={`Account — ${persona.displayName}`}
                title={persona.displayName}
                onClick={() => setMenuOpen((open) => !open)}
              >
                <Avatar name={firstName(persona.displayName)} />
              </button>
              {menuOpen ? (
                <div className="avatar-menu" role="menu" aria-label="Account">
                  <div className="avatar-menu-header">
                    <span className="avatar-menu-name">{persona.displayName}</span>
                    <span className="avatar-menu-meta">
                      {persona.tokenRoles.join(", ")}
                    </span>
                  </div>
                  <Link
                    href="/settings"
                    role="menuitem"
                    className="avatar-menu-item"
                    onClick={() => setMenuOpen(false)}
                  >
                    Settings
                  </Link>
                  <Link
                    href="/privacy"
                    role="menuitem"
                    className="avatar-menu-item"
                    onClick={() => setMenuOpen(false)}
                  >
                    Privacy policy
                  </Link>
                  <a
                    href="https://github.com/RameshSTA/auditmind-ai/issues/new"
                    target="_blank"
                    rel="noreferrer"
                    role="menuitem"
                    className="avatar-menu-item"
                    onClick={() => setMenuOpen(false)}
                  >
                    Send feedback
                  </a>
                  <form
                    action="/api/auth/logout"
                    method="post"
                    className="avatar-menu-signout"
                  >
                    <button type="submit" role="menuitem" className="avatar-menu-item">
                      Sign out
                    </button>
                  </form>
                </div>
              ) : null}
            </div>
          ) : (
            <Link href="/login" className="btn btn-primary px-5 py-2">
              Sign in
            </Link>
          )}
        </div>
      </header>
      <div className="app-main-row">
        {persona ? <Sidebar drawerOpen={drawerOpen} onClose={closeDrawer} /> : null}
        <main
          id="main-content"
          tabIndex={-1}
          className={`main-content${inEngagement ? " workspace-page" : ""}`}
        >
          <div className="shell py-10 pb-16">
            <Providers>
              <PageTransition>{children}</PageTransition>
            </Providers>
          </div>
        </main>
      </div>
      {isPublicPage ? <Footer /> : null}
      {persona && legacyRay && rayOpen ? (
        <>
          <div
            className="ray-slideover-backdrop"
            aria-hidden="true"
            onClick={() => {
              setRayOpen(false);
              rayToggleRef.current?.focus();
            }}
          />
          <aside className="ray-slideover slide-in-right" aria-label="Ray panel">
            <div className="ray-slideover-header">
              <span className="muted">Ray — {legacyRay.label}</span>
              <button
                type="button"
                className="btn px-2.5 py-1.5"
                onClick={() => {
                  setRayOpen(false);
                  rayToggleRef.current?.focus();
                }}
              >
                Close
              </button>
            </div>
            {/* The slide-over sits outside the page-content Providers, and RayPanel reads server
                state through React Query — it needs its own provider or it crashes on open. */}
            <Providers>
              <RayPanel engagementId={legacyRay.engagementId} pageContext={legacyRay.label} />
            </Providers>
          </aside>
        </>
      ) : null}
    </>
  );
}
