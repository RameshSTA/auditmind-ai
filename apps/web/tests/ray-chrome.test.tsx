/**
 * Ray in AppChrome on the legacy engagement section pages — the audit fix
 * for the pages that had only a sidebar link to the standalone Ray page
 * (no page context) and a command-palette action nothing listened to.
 * The path → context mapping is unit-tested directly; the chrome itself is
 * rendered with `renderToString` (the repo's component-test technique) with
 * `next/navigation` mocked, asserting the top-bar Ray button appears on a
 * legacy section page and nowhere Ray already lives.
 */
import { describe, expect, it, vi } from "vitest";
import { renderToString } from "react-dom/server";
import { createElement } from "react";

const mockPath = vi.hoisted(() => ({ pathname: "/engagements/eng-1/findings" }));

vi.mock("next/navigation", () => ({
  usePathname: () => mockPath.pathname,
  useRouter: () => ({ push: () => {} }),
}));

import { AppChrome } from "../src/components/AppChrome";
import { LEGACY_RAY_SECTIONS, legacyRayContext } from "../src/lib/ray-context";

const PERSONA = {
  id: "auditor",
  label: "Raj Patel",
  subject: "dev-auditor",
  displayName: "Raj Patel",
  tokenRoles: ["auditor"],
  note: "",
};

describe("legacyRayContext", () => {
  it("maps every legacy section page to its label", () => {
    for (const [section, label] of Object.entries(LEGACY_RAY_SECTIONS)) {
      expect(legacyRayContext(`/engagements/eng-1/${section}`)).toEqual({
        engagementId: "eng-1",
        label,
      });
    }
  });

  it("returns null where Ray already lives or does not belong", () => {
    expect(legacyRayContext("/engagements/eng-1")).toBeNull(); // workspace shell
    expect(legacyRayContext("/engagements/eng-1/workspace/findings")).toBeNull();
    expect(legacyRayContext("/engagements/eng-1/ray")).toBeNull();
    expect(legacyRayContext("/engagements")).toBeNull();
    expect(legacyRayContext("/login")).toBeNull();
    expect(legacyRayContext("/monitoring")).toBeNull();
    expect(legacyRayContext(null)).toBeNull();
  });
});

describe("AppChrome Ray button", () => {
  it("shows the Ray button on a legacy section page", () => {
    mockPath.pathname = "/engagements/eng-1/findings";
    const html = renderToString(
      createElement(AppChrome, { persona: PERSONA, children: "page" }),
    );
    expect(html).toContain("Show Ray panel");
  });

  it("shows the Ray button on every other legacy section page", () => {
    for (const section of Object.keys(LEGACY_RAY_SECTIONS)) {
      mockPath.pathname = `/engagements/eng-1/${section}`;
      const html = renderToString(
        createElement(AppChrome, { persona: PERSONA, children: "page" }),
      );
      expect(html).toContain("Show Ray panel");
    }
  });

  it("does not show the Ray button on workspace pages, the Ray page, or without a persona", () => {
    mockPath.pathname = "/engagements/eng-1/workspace/findings";
    expect(
      renderToString(createElement(AppChrome, { persona: PERSONA, children: "page" })),
    ).not.toContain("Show Ray panel");
    mockPath.pathname = "/engagements/eng-1/ray";
    expect(
      renderToString(createElement(AppChrome, { persona: PERSONA, children: "page" })),
    ).not.toContain("Show Ray panel");
    mockPath.pathname = "/engagements/eng-1/findings";
    expect(
      renderToString(createElement(AppChrome, { persona: null, children: "page" })),
    ).not.toContain("Show Ray panel");
  });
});
