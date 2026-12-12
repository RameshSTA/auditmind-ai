/**
 * Wave 3 component tests — the new UI sections render their headings and honest states
 * (rendered with `renderToString`, the same technique the other component tests use; the
 * queries stay in their loading state server-side, so these assert structure, not data).
 */
import { describe, expect, it } from "vitest";
import { renderToString } from "react-dom/server";
import { createElement, type ReactElement } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { EvaluationPanel } from "../src/components/EvaluationPanel";
import { FraudDetectionPanel } from "../src/components/FraudDetectionPanel";
import { GovernancePanel } from "../src/components/GovernancePanel";
import { KnowledgeGraphPanel } from "../src/components/KnowledgeGraphPanel";
import { MlExplanationBox } from "../src/components/MlExplanation";
import { ReportsPanel } from "../src/components/ReportsPanel";
import { RiskPanel } from "../src/components/RiskPanel";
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

describe("Wave 3 panels", () => {
  it("EvaluationPanel renders the rule-performance section", () => {
    const html = render(createElement(EvaluationPanel, { engagementId: "eng-1" }));
    expect(html).toContain("Rule performance");
    expect(html).toContain("170 labelled");
  });

  it("RiskPanel renders the feedback-loop section", () => {
    const html = render(createElement(RiskPanel, { engagementId: "eng-1" }));
    expect(html).toContain("Feedback loop");
    expect(html).toContain("never a silent auto-tune");
  });

  it("FraudDetectionPanel renders its triage heading", () => {
    const html = render(createElement(FraudDetectionPanel, { engagementId: "eng-1" }));
    expect(html).toContain("Fraud Detection");
  });

  it("KnowledgeGraphPanel renders the graph-tests section", () => {
    const html = render(createElement(KnowledgeGraphPanel, { engagementId: "eng-1" }));
    expect(html).toContain("Graph tests");
    expect(html).toContain("Create draft findings");
  });

  it("GovernancePanel audit tab renders chain verification and retention", () => {
    const html = render(
      createElement(GovernancePanel, { engagementId: "eng-1", initialTab: "audit" }),
    );
    expect(html).toContain("Hash-chain verification");
    expect(html).toContain("Retention");
    expect(html).toContain("Loading retention");
  });

  it("ReportsPanel states the unsigned-findings block", () => {
    const html = render(createElement(ReportsPanel, { engagementId: "eng-1" }));
    expect(html).toContain("blocked while any finding is still unsigned");
  });

  it("MlExplanationBox renders its loading state", () => {
    const html = render(
      createElement(MlExplanationBox, { engagementId: "eng-1", scoreId: "score-1" }),
    );
    expect(html).toContain("Loading explanation");
  });
});
