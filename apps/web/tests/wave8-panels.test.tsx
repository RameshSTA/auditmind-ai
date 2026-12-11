/**
 * Wave 8 — the three new panels' presentational views, rendered with
 * `renderToString` (the same technique the other component tests use). The
 * data-fetching wrappers are not rendered here; these cover what each view
 * shows once data arrives: the explanation's drivers, numbers, counter-
 * evidence and confidence note; the challenge's verdicts and the adjudicator
 * routing; the benchmark's comparison, scheme ranking, per-alert cost of
 * waiting, and the ACFE caveat on every number.
 */
import { describe, expect, it } from "vitest";
import { renderToString } from "react-dom/server";
import { createElement } from "react";

import { AnomalyExplanationView } from "../src/components/AnomalyExplanationPanel";
import { FindingChallengeView } from "../src/components/FindingChallengePanel";
import { AcfeBenchmarkView } from "../src/components/AcfeBenchmarkPanel";
import type {
  AcfeBenchmark,
  AnomalyExplanation,
  SubagentActivity,
  XeroQueueItem,
} from "../src/lib/types";

const EXPLANATION: AnomalyExplanation = {
  anomaly_id: "anom-1",
  engagement_id: "eng-1",
  anomaly_type: "duplicate_payment",
  severity: "high",
  status: "open",
  transaction_id: "txn-1",
  summary:
    "This $6,200 payment to Meridian Supplies is 5.9× the vendor's median, posted on a Sunday, 1 day before period end.",
  verbalisation:
    "This $6,200 payment to Meridian Supplies is 5.9× the vendor's median [driver:vendor_median_multiple].",
  llm_verbalisation: null,
  drivers: [
    {
      driver_id: "vendor_median_multiple",
      label: "Vendor median multiple",
      text: "Amount $6,200 is 5.9× the vendor median $1,050.",
      evidence: { multiple: "5.9" },
    },
    {
      driver_id: "weekend_posting",
      label: "Weekend posting",
      text: "Posted on a Sunday.",
      evidence: { weekday: "Sunday" },
    },
  ],
  numbers: {
    amount: "6200",
    vendor_median: "1050",
    multiple: "5.9",
    z_score: "2.1",
    percentile: "100.0",
  },
  source_links: [
    {
      kind: "transaction",
      subject_id: "txn-1",
      label: "Flagged transaction txn-1",
    },
  ],
  counter_evidence: ["Check whether the payment matches a legitimate invoice."],
  confidence: "high",
  confidence_note: "Confidence is not higher because the vendor has only 5 payments.",
  cost_of_waiting: { months_undetected: 1, cost_of_waiting_usd: "9900" },
  generated_at: "2026-12-03T09:00:00+00:00",
};

const CHALLENGER: SubagentActivity = {
  id: "act-1",
  engagement_id: "eng-1",
  run_id: "run-1",
  role: "challenger",
  model_alias: "audit-long-doc",
  task: "Challenge the draft.",
  summary: "The duplicate driver does not support the amount claimed.",
  verdict: "challenge",
  confidence: 0.4,
  challenge_notes: null,
  created_at: "2026-12-03T09:00:00+00:00",
};

const ADJUDICATOR: SubagentActivity = {
  ...CHALLENGER,
  id: "act-2",
  role: "adjudicator",
  model_alias: "audit-escalation",
  summary: "The finding stands: the challenge is answered.",
  verdict: "agree",
  confidence: 0.7,
};

const BENCHMARK: AcfeBenchmark = {
  industry: "construction",
  size_band: "under_100",
  size_band_requested: "under_100",
  employee_count: 40,
  median_loss_usd: "141000",
  median_loss_basis: "ACFE 2024 benchmark — survey of investigated cases.",
  median_months_undetected: 12,
  median_monthly_loss_usd: "9900",
  monthly_loss_basis: "ACFE 2024 benchmark — survey of investigated cases.",
  annual_revenue_usd: "2000000",
  revenue_at_risk_usd: "100000.00",
  revenue_at_risk_basis: "ACFE 2024 benchmark — survey of investigated cases.",
  schemes_ranked: [
    {
      scheme: "asset_misappropriation",
      label: "Asset misappropriation",
      case_share_pct: 89,
      median_loss_usd: "120000",
      basis: "ACFE 2024 benchmark.",
    },
    {
      scheme: "corruption",
      label: "Corruption",
      case_share_pct: 48,
      median_loss_usd: "200000",
      basis: "ACFE 2024 benchmark.",
    },
    {
      scheme: "financial_statement_fraud",
      label: "Financial-statement fraud",
      case_share_pct: 5,
      median_loss_usd: "766000",
      basis: "ACFE 2024 benchmark.",
    },
  ],
  schemes_basis: "Ranked by ACFE 2024 case frequency overall.",
  detection_mix: [
    { method: "tips", label: "Tips", share_pct: 43, basis: "ACFE 2024." },
    { method: "internal_audit", label: "Internal audit", share_pct: 14, basis: "ACFE 2024." },
    { method: "external_audit", label: "External audit", share_pct: 3, basis: "ACFE 2024." },
  ],
  caveat:
    "ACFE 2024 benchmark. ACFE is a survey of investigated cases, not a population sample — every figure here is a benchmark for comparison, never a prediction for this client.",
  open_alerts: 1,
  open_alerts_by_severity: { high: 1 },
  total_cost_of_waiting_usd: "9900",
  max_single_cost_of_waiting_usd: "9900",
  alerts_with_cost_of_waiting: 1,
  cost_of_waiting_basis: "ACFE 2024 benchmark — not a prediction.",
  client_vs_acfe_median:
    "This engagement's open alerts already carry $9,900.00 of benchmark cost of waiting, against the ACFE median loss of $141,000.00 per case.",
};

const QUEUE: XeroQueueItem[] = [
  {
    anomaly_id: "anom-1",
    anomaly_type: "duplicate_payment",
    severity: "high",
    transaction_id: "txn-1",
    detected_at: "2026-12-03T09:00:00+00:00",
    details: {},
    sync_run_id: "run-1",
    cost_of_waiting: { months_undetected: 1, cost_of_waiting_usd: "9900" },
  },
];

describe("AnomalyExplanationView", () => {
  it("shows the summary, drivers, numbers, counter-evidence and confidence note", () => {
    const html = renderToString(
      createElement(AnomalyExplanationView, { explanation: EXPLANATION }),
    );
    expect(html).toContain("5.9× the vendor");
    expect(html).toContain("Vendor median multiple");
    expect(html).toContain("Posted on a Sunday");
    expect(html).toContain("z score");
    expect(html).toContain("Flagged transaction txn-1");
    expect(html).toContain("What would disprove it");
    expect(html).toContain("Check whether the payment matches a legitimate invoice");
    expect(html).toContain("Confidence:");
    expect(html).toContain("only 5 payments");
    expect(html).toContain("Cost of waiting");
    expect(html).toContain("9,900");
    expect(html).toContain("not a prediction");
  });
});

describe("FindingChallengeView", () => {
  it("shows the challenge, the adjudication, and the routing note", () => {
    const html = renderToString(
      createElement(FindingChallengeView, {
        challenges: [CHALLENGER, ADJUDICATOR],
        routedToAdjudicator: true,
      }),
    );
    expect(html).toContain("challenger");
    expect(html).toContain("audit-long-doc");
    expect(html).toContain("does not support the amount claimed");
    expect(html).toContain("adjudicator");
    expect(html).toContain("audit-escalation");
    expect(html).toContain("The finding stands");
    expect(html).toContain("routed to the adjudicator");
  });

  it("says plainly when no challenge has been run", () => {
    const html = renderToString(
      createElement(FindingChallengeView, {
        challenges: [],
        routedToAdjudicator: false,
      }),
    );
    expect(html).toContain("No second-model challenge has been run");
  });
});

describe("AcfeBenchmarkView", () => {
  it("shows the comparison, the scheme ranking, and the per-alert cost of waiting", () => {
    const html = renderToString(
      createElement(AcfeBenchmarkView, { benchmark: BENCHMARK, queue: QUEUE }),
    );
    expect(html).toContain("$9,900.00 of benchmark cost of waiting");
    expect(html).toContain("$141,000");
    expect(html).toContain("Asset misappropriation");
    expect(html).toContain("Financial-statement fraud");
    const asset = html.indexOf("Asset misappropriation");
    const corruption = html.indexOf("Corruption");
    const statements = html.indexOf("Financial-statement fraud");
    expect(asset).toBeLessThan(corruption);
    expect(corruption).toBeLessThan(statements);
    expect(html).toContain("Tips");
    expect(html).toContain("43");
    expect(html).toContain("Internal audit");
    expect(html).toContain("duplicate_payment");
    expect(html).toContain("high");
    expect(html).toContain("9,900");
    expect(html).toContain("survey of investigated cases, not a population sample");
    expect(html).toContain("never a prediction for this client");
  });
});
