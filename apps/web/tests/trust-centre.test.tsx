/**
 * Wave 4 frontend tests — the Trust Centre panel renders its headings and
 * honest states (rendered with `renderToString`, the same technique the
 * other component tests use; the queries stay in their loading state
 * server-side, so these assert structure, not data).
 */
import { describe, expect, it } from "vitest";
import { renderToString } from "react-dom/server";
import { createElement, type ReactElement } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { TrustCentrePanel } from "../src/components/TrustCentrePanel";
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

describe("Wave 4 frontend", () => {
  it("TrustCentrePanel renders all six sections", () => {
    const html = render(createElement(TrustCentrePanel, null));
    expect(html).toContain("SOC 2 readiness — checklist");
    expect(html).toContain("SOC 2 Type II readiness tracker");
    expect(html).toContain("Model cards");
    expect(html).toContain("Published eval reports");
    expect(html).toContain("Sub-processors &amp; data residency");
    expect(html).toContain("Disclosures");
    expect(html).toContain("Request the SOC 2 report");
  });

  it("TrustCentrePanel states the Type II honesty, INDEX pricing and measured-only publication", () => {
    const html = render(createElement(TrustCentrePanel, null));
    expect(html).toContain("SOC 2 Type II");
    expect(html).toContain("INDEX data");
    expect(html).toContain("Publish measured numbers or publish nothing");
    expect(html).toContain("no SOC 2 Type II report exists yet");
  });

  it("TrustCentrePanel asks for the report request details", () => {
    const html = render(createElement(TrustCentrePanel, null));
    expect(html).toContain("Your name");
    expect(html).toContain("Work email");
    expect(html).toContain("Organisation");
    expect(html).toContain("Record my request");
  });
});

describe("Wave E frontend", () => {
  it("TrustCentrePanel renders the Type II readiness tracker honestly", () => {
    const html = render(createElement(TrustCentrePanel, null));
    expect(html).toContain("SOC 2 Type II readiness tracker");
    expect(html).toContain("Eight steps, from auditor selection");
    expect(html).toContain("report reference");
    expect(html).toContain("Admin / Compliance Manager only");
  });
});
