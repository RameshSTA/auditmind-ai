/**
 * Wave 2 frontend tests — the Xero sync panel renders its headings and honest
 * states (rendered with `renderToString`, the same technique the other
 * component tests use; the queries stay in their loading state server-side,
 * so these assert structure, not data).
 */
import { describe, expect, it } from "vitest";
import { renderToString } from "react-dom/server";
import { createElement, type ReactElement } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { XeroSyncPanel } from "../src/components/XeroSyncPanel";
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

describe("Wave 2 frontend", () => {
  it("XeroSyncPanel renders the sync, queue, digest and jobs sections", () => {
    const html = render(createElement(XeroSyncPanel, { engagementId: "eng-1" }));
    expect(html).toContain("Sync runs — reconciliation proof");
    expect(html).toContain("Exception queue — triage first");
    expect(html).toContain("Weekly digest");
    expect(html).toContain("Scheduled jobs");
    expect(html).toContain("Run sync now");
    expect(html).toContain("Re-scan monitoring");
    expect(html).toContain("Run due jobs now");
  });

  it("XeroSyncPanel states the read-first rule and the reconciliation proof", () => {
    const html = render(createElement(XeroSyncPanel, { engagementId: "eng-1" }));
    expect(html).toContain(
      "Every sync records a proof: the count stored for each resource",
    );
    expect(html).toContain("Newly synced data re-runs the rule engine automatically");
    expect(html).toContain("A weekly digest, not a live firehose");
    expect(html).toContain("no separate scheduler service");
  });
});
