// @vitest-environment jsdom
/**
 * Regression: opening Ray on a legacy section page (Findings, Risk, Reports…) crashed with
 * "No QueryClient set" because the slide-over was mounted outside the page-content Providers.
 * The stub below calls useQueryClient() exactly like the real RayPanel's useQuery does.
 */
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { useQueryClient } from "@tanstack/react-query";

vi.mock("next/navigation", () => ({
  usePathname: () => "/engagements/eng-1/findings",
  useRouter: () => ({ push: () => {} }),
}));
vi.mock("../src/components/RayPanel", () => ({
  RayPanel: () => {
    useQueryClient();
    return <div data-testid="ray-panel-stub">Ray</div>;
  },
}));
vi.mock("../src/lib/client-api", () => ({ bffGet: async () => [] }));

import { AppChrome } from "../src/components/AppChrome";

afterEach(cleanup);

// jsdom has no matchMedia; the chrome reads it for the mobile breakpoint.
window.matchMedia ??= ((query: string) => ({
  matches: false,
  media: query,
  addEventListener: () => {},
  removeEventListener: () => {},
  addListener: () => {},
  removeListener: () => {},
  onchange: null,
  dispatchEvent: () => false,
})) as typeof window.matchMedia;

describe("legacy Ray slide-over", () => {
  it("opens without a missing-QueryClient crash", () => {
    render(
      <AppChrome
        persona={{
          id: "auditor",
          label: "Raj Patel",
          subject: "dev-auditor",
          displayName: "Raj Patel",
          tokenRoles: ["auditor"],
          note: "",
        }}
      >
        page
      </AppChrome>,
    );
    fireEvent.click(screen.getByRole("button", { name: "Show Ray panel" }));
    expect(screen.getByTestId("ray-panel-stub")).toBeTruthy();
  });
});
