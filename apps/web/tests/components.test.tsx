/**
 * Phase 6 component tests — rendered with `renderToString`, the same
 * technique the workspace tests use (no @testing-library in this repo).
 * These cover what unit tests of pure helpers cannot: that a component
 * actually renders its props into the DOM, including its honest empty
 * states, and that the Ray pane shows the page context it will send.
 */
import { describe, expect, it } from "vitest";
import { renderToString } from "react-dom/server";
import { createElement } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { DashboardWidgets } from "../src/components/DashboardWidgets";
import { RayPanel } from "../src/components/RayPanel";
import { ToastProvider } from "../src/components/Toast";
import type { DashboardData, DashboardWidget } from "../src/lib/types";

const WIDGETS: DashboardWidget[] = [
  { type: "heatmap", title: "Anomaly heatmap" },
  { type: "vendor_network", title: "Vendor network" },
  { type: "trends", title: "Monthly trends" },
  { type: "top_findings", title: "Top findings" },
];

const FULL_DATA: DashboardData = {
  heatmap: [
    { anomaly_type: "duplicate", severity: "high", count: 3 },
    { anomaly_type: "duplicate", severity: "low", count: 1 },
  ],
  vendor_network_nodes: [
    { name: "acme supplies", transaction_count: 12, anomaly_count: 2 },
  ],
  vendor_network_edges: [
    { source: "acme supplies", target: "acme pty ltd", shared_entity_id: "e-1" },
  ],
  trends: [
    { month: "2026-11", transaction_count: 40, anomaly_count: 3, mean_risk_score: 12.5 },
    { month: "2026-12", transaction_count: 55, anomaly_count: 1, mean_risk_score: 8.0 },
  ],
  top_findings: [
    {
      id: "f-1",
      title: "Duplicate payment",
      severity: "high",
      status: "draft",
    },
  ],
};

const EMPTY_DATA: DashboardData = {
  heatmap: [],
  vendor_network_nodes: [],
  vendor_network_edges: [],
  trends: [],
  top_findings: [],
};

describe("DashboardWidgets", () => {
  it("renders every widget with its data", () => {
    const html = renderToString(
      createElement(DashboardWidgets, { widgets: WIDGETS, data: FULL_DATA }),
    );
    expect(html).toContain("Anomaly heatmap");
    expect(html).toContain("duplicate");
    expect(html).toContain("acme supplies");
    expect(html).toContain("acme pty ltd");
    expect(html).toContain("2026-11");
    expect(html).toContain("Duplicate payment");
  });

  it("renders honest empty states instead of empty grids", () => {
    const html = renderToString(
      createElement(DashboardWidgets, { widgets: WIDGETS, data: EMPTY_DATA }),
    );
    expect(html).toContain("No anomalies yet");
    expect(html).toContain("No vendors yet");
    expect(html).toContain("No monthly data yet");
  });

  it("renders only the widgets it is given", () => {
    const html = renderToString(
      createElement(DashboardWidgets, {
        widgets: [{ type: "trends", title: "Monthly trends" }],
        data: FULL_DATA,
      }),
    );
    expect(html).toContain("Monthly trends");
    expect(html).not.toContain("Anomaly heatmap");
    expect(html).not.toContain("Duplicate payment");
  });
});

describe("RayPanel", () => {
  it("shows the page context in the header and hides it when absent", () => {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    const withContext = renderToString(
      createElement(
        QueryClientProvider,
        { client },
        createElement(
          ToastProvider,
          null,
          createElement(RayPanel, {
            engagementId: "eng-1",
            pageContext: "Models — Model registry tab",
          }),
        ),
      ),
    );
    // renderToString inserts a `<!-- -->` comment between the static label
    // and the expression, so assert the two halves separately.
    expect(withContext).toContain("Looking at:");
    expect(withContext).toContain("Models — Model registry tab");

    const withoutContext = renderToString(
      createElement(
        QueryClientProvider,
        { client },
        createElement(
          ToastProvider,
          null,
          createElement(RayPanel, { engagementId: "eng-1" }),
        ),
      ),
    );
    expect(withoutContext).not.toContain("Looking at:");
  });
});
