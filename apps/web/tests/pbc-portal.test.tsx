/**
 * Wave 3 frontend tests — the PBC auditor panel and the client portal render
 * their headings and honest states (rendered with `renderToString`, the same
 * technique the other component tests use; the queries stay in their loading
 * state server-side, so these assert structure, not data).
 */
import { describe, expect, it } from "vitest";
import { renderToString } from "react-dom/server";
import { createElement, type ReactElement } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { ClientPortalPanel } from "../src/components/ClientPortalPanel";
import { PbcPanel } from "../src/components/PbcPanel";
import { ToastProvider } from "../src/components/Toast";

function render(element: ReactElement): string {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return renderToString(
    createElement(
      QueryClientProvider,
      { client },
      createElement(ToastProvider, null, element),
    ),
  );
}

describe("Wave 3 frontend", () => {
  it("PbcPanel renders the completeness, builder, queue, templates, links and setup sections", () => {
    const html = render(createElement(PbcPanel, { engagementId: "eng-1" }));
    expect(html).toContain("Completeness — live");
    expect(html).toContain("Evidence requests — request list builder");
    expect(html).toContain("Prescreen review queue");
    expect(html).toContain("Roll-forward templates");
    expect(html).toContain("Client access — magic links");
    expect(html).toContain("Reminders — due-date nudges");
    expect(html).toContain("Setup — what is configured");
  });

  it("PbcPanel states the prescreen rule, the free seats, and the mail limit", () => {
    const html = render(createElement(PbcPanel, { engagementId: "eng-1" }));
    expect(html).toContain("never auto-accepted below the confidence threshold");
    expect(html).toContain("Client seats are free");
    expect(html).toContain("never marks them sent");
    expect(html).toContain("Add request");
    expect(html).toContain("Save template from");
  });

  it("ClientPortalPanel renders the client's own view with upload and comments", () => {
    const html = render(createElement(ClientPortalPanel, { token: "tok-1" }));
    expect(html).toContain("Your evidence requests");
    expect(html).toContain("No account needed");
  });
});
