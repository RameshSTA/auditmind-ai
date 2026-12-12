// @vitest-environment jsdom
/**
 * Workspace shell, Databricks restyle — the chrome the user actually sees:
 * the merged sidebar groups + New menu (every item a real route), the theme
 * switcher (system/light/dark, whole-app, synced), the mobile drawer
 * (Escape + scrim, focus back to the hamburger), the tab strip, the Ray
 * toggle, and the workspace home cards.
 *
 * Route existence is checked against the real filesystem: every page.tsx
 * under src/app (minus src/app/api) becomes a route pattern, and each nav
 * href must match one — so a nav item can never silently point at a 404.
 * Interactive parts render with @testing-library/react; pure nav data is
 * asserted directly.
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactElement } from "react";

const mockPath = vi.hoisted(() => ({ pathname: "/engagements/eng-1" }));
const mockPush = vi.hoisted(() => vi.fn());

vi.mock("next/navigation", () => ({
  usePathname: () => mockPath.pathname,
  useRouter: () => ({ push: mockPush }),
}));

// RayPanel talks to the BFF; the shell tests only need the pane to appear.
vi.mock("../src/components/RayPanel", () => ({
  RayPanel: () => <div data-testid="ray-panel-stub">Ray</div>,
}));

// Memberships for the engagement switcher — empty list, so the shell falls
// back to the "Current engagement" option and renders without a network.
vi.mock("../src/lib/client-api", () => ({
  bffGet: async () => [],
}));

import { AppChrome } from "../src/components/AppChrome";
import { CommandPalette } from "../src/components/CommandPalette";
import { SettingsPanel } from "../src/components/SettingsPanel";
import { Sidebar } from "../src/components/Sidebar";
import { WorkspaceHome } from "../src/components/WorkspaceHome";
import { WorkspaceShell } from "../src/components/WorkspaceShell";
import { WorkspaceTabs } from "../src/components/WorkspaceTabs";
import { newMenuItems, sidebarGroups } from "../src/lib/nav";
import { applyTheme, getStoredTheme, THEME_KEY } from "../src/lib/theme";
import {
  sectionByKey,
  tabForSection,
  WORKSPACE_SECTIONS,
} from "../src/lib/workspace";

const PERSONA = {
  id: "auditor",
  label: "Ramesh Shrestha",
  subject: "dev-auditor",
  displayName: "Ramesh Shrestha",
  tokenRoles: ["Auditor"],
  note: "",
};

// --- Real routes, read from the filesystem -------------------------------

const APP_DIR = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  "../src/app",
);

/** "/engagements/[engagementId]/workspace/[section]" style patterns. */
function routePatterns(): string[] {
  const patterns: string[] = [];
  function walk(dir: string, prefix: string): void {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      if (entry.name === "api") continue;
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) {
        walk(full, `${prefix}/${entry.name}`);
      } else if (entry.name === "page.tsx") {
        patterns.push(prefix || "/");
      }
    }
  }
  walk(APP_DIR, "");
  return patterns;
}

const PATTERNS = routePatterns();

function routeExists(href: string): boolean {
  const pathname = (href.split("#")[0] ?? "").split("?")[0] ?? "";
  const segments = pathname.split("/").filter(Boolean);
  return PATTERNS.some((pattern) => {
    const parts = pattern.split("/").filter(Boolean);
    if (parts.length !== segments.length) return false;
    return parts.every(
      (part, i) => part.startsWith("[") || part === segments[i],
    );
  });
}

function renderWithQuery(ui: ReactElement) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>{ui}</QueryClientProvider>,
  );
}

function stubMatchMedia(dark: boolean) {
  const listeners = new Set<(e: { matches: boolean }) => void>();
  const media = {
    matches: dark,
    media: "(prefers-color-scheme: dark)",
    addEventListener: (_type: string, fn: (e: { matches: boolean }) => void) => {
      listeners.add(fn);
    },
    removeEventListener: (_type: string, fn: (e: { matches: boolean }) => void) => {
      listeners.delete(fn);
    },
    dispatch: (matches: boolean) => {
      for (const fn of listeners) fn({ matches });
    },
  };
  Object.defineProperty(window, "matchMedia", {
    configurable: true,
    value: vi.fn(() => media),
  });
  return media;
}

beforeEach(() => {
  mockPath.pathname = "/engagements/eng-1";
  mockPush.mockClear();
  window.localStorage.clear();
  document.documentElement.removeAttribute("data-theme");
});

afterEach(() => cleanup());

// --- Sidebar groups + New menu ------------------------------------------

describe("sidebar groups and New menu resolve to real routes", () => {
  it("has the Databricks groups in order, Monitoring exactly once", () => {
    const groups = sidebarGroups("eng-1");
    expect(groups.map((g) => g.label)).toEqual([
      "Workspace",
      "Data Engineering",
      "Analytics",
      "AI/ML",
      "Audit Assurance",
      "Administration",
    ]);
    const labels = groups.flatMap((g) => g.items.map((i) => i.label));
    expect(labels.filter((l) => l === "Monitoring")).toHaveLength(1);
    expect(labels.filter((l) => l === "Investigations")).toHaveLength(1);
  });

  it("every grouped item links to a route that exists, with no duplicate hrefs", () => {
    const items = sidebarGroups("eng-1").flatMap((g) => g.items);
    expect(items.length).toBeGreaterThan(15);
    const hrefs = new Set<string>();
    for (const item of items) {
      expect(routeExists(item.href), `${item.label} -> ${item.href}`).toBe(true);
      expect(hrefs.has(item.href), `duplicate href ${item.href}`).toBe(false);
      hrefs.add(item.href);
    }
  });

  it("outside an engagement the sidebar is just the global pages", () => {
    const items = sidebarGroups(null).flatMap((g) => g.items);
    expect(items.map((i) => i.label)).toEqual([
      "Dashboard",
      "Monitoring",
      "Trust Centre",
    ]);
    for (const item of items) {
      expect(routeExists(item.href), item.href).toBe(true);
    }
  });

  it("the New menu has all six items, each to a real route", () => {
    const items = newMenuItems("eng-1");
    expect(items.map((i) => i.label)).toEqual([
      "New investigation",
      "Upload evidence",
      "New notebook",
      "New query",
      "New dashboard",
      "New job",
    ]);
    for (const item of items) {
      expect(routeExists(item.href), `${item.label} -> ${item.href}`).toBe(true);
    }
  });

  it("renders the groups, the New button, and Settings at the bottom", () => {
    const { container } = render(<Sidebar />);
    expect(screen.getByRole("button", { name: /New/ })).toBeTruthy();
    // The group label and the "Workspace" nav item share a label — read the
    // labels off their own elements instead of the whole document.
    const labels = Array.from(
      container.querySelectorAll(".sidebar-group-label"),
    ).map((el) => el.textContent);
    expect(labels).toEqual([
      "Workspace",
      "Data Engineering",
      "Analytics",
      "AI/ML",
      "Audit Assurance",
      "Administration",
    ]);
    expect(screen.getByRole("link", { name: "Settings" })).toBeTruthy();
    // New menu opens to the real items.
    fireEvent.click(screen.getByRole("button", { name: /New/ }));
    expect(screen.getByRole("menuitem", { name: "New investigation" })).toBeTruthy();
    expect(screen.getByRole("menuitem", { name: "Upload evidence" })).toBeTruthy();
  });
});

// --- Theme switcher -------------------------------------------------------

describe("theme switcher (system / light / dark)", () => {
  it("cycles system/light/dark and sets data-theme on <html>", () => {
    stubMatchMedia(false);
    render(<SettingsPanel />);
    const system = screen.getByRole("button", { name: "System" });
    const light = screen.getByRole("button", { name: "Light" });
    const dark = screen.getByRole("button", { name: "Dark" });

    fireEvent.click(dark);
    expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
    expect(window.localStorage.getItem(THEME_KEY)).toBe("dark");
    expect(getStoredTheme()).toBe("dark");

    fireEvent.click(light);
    expect(document.documentElement.hasAttribute("data-theme")).toBe(false);
    expect(window.localStorage.getItem(THEME_KEY)).toBe("light");

    fireEvent.click(system);
    expect(window.localStorage.getItem(THEME_KEY)).toBe("system");
    // OS is light in this stub, so system resolves to light.
    expect(document.documentElement.hasAttribute("data-theme")).toBe(false);
  });

  it("system follows a dark OS, and the stored preference is 'system'", () => {
    stubMatchMedia(true);
    render(<SettingsPanel />);
    fireEvent.click(screen.getByRole("button", { name: "System" }));
    expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
    expect(getStoredTheme()).toBe("system");
  });

  it("stays in sync when another control (the palette toggle) changes the theme", () => {
    stubMatchMedia(false);
    render(<SettingsPanel />);
    // applyTheme runs outside a React event, so flush it with act.
    act(() => applyTheme("dark"));
    expect(screen.getByRole("button", { name: "Dark" }).getAttribute("aria-pressed")).toBe("true");
    act(() => applyTheme("light"));
    expect(screen.getByRole("button", { name: "Light" }).getAttribute("aria-pressed")).toBe("true");
  });

  it("row highlights stay readable in dark mode — dark blue-grey, never white", () => {
    const css = fs.readFileSync(
      path.resolve(APP_DIR, "globals.css"),
      "utf8",
    );
    const darkBlock = /\[data-theme="dark"\]\s*\{([\s\S]*?)\n\}/.exec(css);
    expect(darkBlock, "dark theme block in globals.css").toBeTruthy();
    const block = darkBlock?.[1] ?? "";
    const hover = /--row-hover:\s*([\d\s]+);/.exec(block)?.[1]?.trim();
    const selected = /--row-selected:\s*([\d\s]+);/.exec(block)?.[1]?.trim();
    expect(hover).toBe("44 74 87");
    expect(selected).toBe("53 88 106");
    expect(hover).not.toBe("255 255 255");
    expect(selected).not.toBe("255 255 255");
  });
});

// --- Mobile drawer --------------------------------------------------------

describe("mobile drawer", () => {
  it("opens from the hamburger, closes on Escape, focus returns to the hamburger", () => {
    const { container } = render(
      <AppChrome persona={PERSONA}>page</AppChrome>,
    );
    const hamburger = screen.getByRole("button", { name: "Open navigation menu" });
    fireEvent.click(hamburger);
    expect(container.querySelector(".sidebar-drawer-open")).toBeTruthy();
    expect(container.querySelector(".sidebar-scrim")).toBeTruthy();

    // The Escape handler runs outside React's event system, so flush the
    // state update with act before asserting on the re-rendered DOM.
    act(() => {
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    });
    expect(container.querySelector(".sidebar-drawer-open")).toBeNull();
    expect(container.querySelector(".sidebar-scrim")).toBeNull();
    expect(document.activeElement).toBe(hamburger);
  });

  it("closes on scrim click", () => {
    const { container } = render(
      <AppChrome persona={PERSONA}>page</AppChrome>,
    );
    fireEvent.click(screen.getByRole("button", { name: "Open navigation menu" }));
    const scrim = container.querySelector(".sidebar-scrim");
    expect(scrim).toBeTruthy();
    fireEvent.click(scrim as Element);
    expect(container.querySelector(".sidebar-drawer-open")).toBeNull();
  });
});

// --- Tab strip + Ray toggle ----------------------------------------------

describe("workspace shell tabs and Ray pane", () => {
  it("renders tabs from lib/workspace with the active tab selected", () => {
    const tabs = [
      tabForSection(sectionByKey("workspace"), "eng-1"),
      tabForSection(sectionByKey("catalog"), "eng-1"),
    ];
    render(
      <WorkspaceTabs tabs={tabs} activeKey="workspace" onSelect={() => {}} onClose={() => {}} />,
    );
    const workspaceTab = screen.getByRole("tab", { name: "Workspace" });
    expect(workspaceTab.getAttribute("aria-selected")).toBe("true");
    expect(screen.getByRole("tab", { name: "Catalog" }).getAttribute("aria-selected")).toBe("false");
    expect(screen.getByRole("button", { name: "Close Catalog tab" })).toBeTruthy();
  });

  it("Ray toggle shows and hides the panel; the main pane animates on section change", async () => {
    const { container } = renderWithQuery(
      <WorkspaceShell engagementId="eng-1">section content</WorkspaceShell>,
    );
    expect(container.querySelector(".workspace-main-pane.view-enter")).toBeTruthy();
    expect(screen.queryByTestId("ray-panel-stub")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Show Ray panel" }));
    expect(screen.getByTestId("ray-panel-stub")).toBeTruthy();
    expect(container.querySelector(".workspace-side-pane.slide-in-right")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Hide Ray panel" }));
    expect(screen.queryByTestId("ray-panel-stub")).toBeNull();
  });
});

// --- Command palette ------------------------------------------------------

describe("command palette", () => {
  it("trigger shows the Databricks placeholder and Ctrl+P opens it", () => {
    render(<CommandPalette />);
    expect(
      screen.getByRole("button", {
        name: /Search findings, documents, vendors and pages/,
      }),
    ).toBeTruthy();

    // The palette's keydown listener runs outside React's event system —
    // flush with act before asserting on the re-rendered DOM.
    act(() => {
      document.dispatchEvent(
        new KeyboardEvent("keydown", { key: "p", ctrlKey: true, bubbles: true }),
      );
    });
    expect(screen.getByRole("dialog", { name: "Command palette" })).toBeTruthy();
    expect(
      screen.getByPlaceholderText("Search findings, documents, vendors and pages…"),
    ).toBeTruthy();

    fireEvent.keyDown(
      screen.getByPlaceholderText("Search findings, documents, vendors and pages…"),
      { key: "Escape" },
    );
    expect(screen.queryByRole("dialog", { name: "Command palette" })).toBeNull();
  });

  it("never wraps the trigger text: the label truncates, Ctrl+K is one chip", () => {
    // Regression (9 Dec 2026): at laptop widths the trigger shrank below
    // its text and the placeholder wrapped onto two lines while "Ctrl K"
    // wrapped too. The label is now a truncating flex child; the icon and
    // the chip are fixed and can never wrap.
    render(<CommandPalette />);
    const trigger = screen.getByRole("button", {
      name: /Search findings, documents, vendors and pages/,
    });
    const label = trigger.querySelector(".command-trigger-label");
    expect(label).toBeTruthy();
    expect(label?.textContent).toBe("Search findings, documents, vendors and pages…");
    const kbd = trigger.querySelector(".kbd");
    expect(kbd).toBeTruthy();
    expect(kbd?.textContent).toBe("Ctrl K");
  });
});

// --- Workspace home --------------------------------------------------------

describe("workspace home", () => {
  it("renders the greeting and four cards with real hrefs", () => {
    const { container } = render(
      <WorkspaceHome
        firstName="Ramesh"
        dateLabel="Dec 3, 2026"
        engagementId="eng-1"
        engagementName="Meridian Supplies"
      />,
    );
    expect(screen.getByText("Welcome back, Ramesh")).toBeTruthy();
    const links = Array.from(container.querySelectorAll("a.workspace-home-card"));
    expect(links).toHaveLength(4);
    const hrefs = links.map((a) => a.getAttribute("href") ?? "");
    expect(hrefs).toContain("/engagements/eng-1#doc-upload");
    expect(hrefs).toContain("/engagements/eng-1/workspace/investigations");
    expect(hrefs).toContain("/engagements/eng-1/workspace/governance?tab=signoff");
    expect(hrefs).toContain("/engagements/eng-1/ray");
    for (const href of hrefs) {
      expect(routeExists(href), href).toBe(true);
    }
    for (const key of WORKSPACE_SECTIONS.map((s) => s.key)) {
      expect(routeExists(`/engagements/eng-1/workspace/${key}`), key).toBe(true);
    }
  });
});

// --- AppChrome: skip link, flush engagement pages, no workspace footer ----

describe("AppChrome", () => {
  it("skip link is first, main is flush inside an engagement, no footer in the workspace", () => {
    const { container } = render(
      <AppChrome persona={PERSONA}>page</AppChrome>,
    );
    const skip = screen.getByRole("link", { name: "Skip to content" });
    expect(skip.getAttribute("href")).toBe("#main-content");
    const main = container.querySelector("main#main-content");
    expect(main).toBeTruthy();
    expect(main?.className).toContain("workspace-page");
    expect(container.querySelector(".site-footer")).toBeNull();
  });

  it("avatar menu lists Settings, Privacy policy, Send feedback, Sign out", () => {
    render(<AppChrome persona={PERSONA}>page</AppChrome>);
    fireEvent.click(screen.getByRole("button", { name: /Account — Ramesh Shrestha/ }));
    expect(screen.getByRole("menuitem", { name: "Settings" }).getAttribute("href")).toBe("/settings");
    expect(screen.getByRole("menuitem", { name: "Privacy policy" }).getAttribute("href")).toBe("/privacy");
    const feedback = screen.getByRole("menuitem", { name: "Send feedback" });
    expect(feedback.getAttribute("href")).toContain("github.com/RameshSTA/auditmind-ai/issues/new");
    expect(screen.getByRole("menuitem", { name: "Sign out" })).toBeTruthy();
  });

  it("keeps the footer on the landing page and the normal padding there", () => {
    mockPath.pathname = "/";
    const { container } = render(
      <AppChrome persona={PERSONA}>page</AppChrome>,
    );
    expect(container.querySelector(".site-footer")).toBeTruthy();
    expect(container.querySelector("main")?.className).not.toContain("workspace-page");
  });
});
