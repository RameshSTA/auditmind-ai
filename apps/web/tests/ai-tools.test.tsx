/**
 * Wave 2 frontend tests — the AI-tools UI: clickable citations, the chunk viewer, the
 * provenance panel, the standing-evaluation + AI-settings sections. Rendered with
 * `renderToString` like the other component tests (queries stay pending unless the
 * QueryClient cache is pre-seeded).
 */
import { describe, expect, it } from "vitest";
import { renderToString } from "react-dom/server";
import { createElement } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import {
  extractChunkCitations,
  formatScore,
  standingBenfordNote,
  standingRuleRows,
  withCitationLinks,
} from "../src/lib/ai-tools";
import { ChunkDetailView } from "../src/components/ChunkViewer";
import { RunProvenanceView } from "../src/components/ProvenancePanel";
import { EvaluationPanel } from "../src/components/EvaluationPanel";
import { RayPanel } from "../src/components/RayPanel";
import { ToastProvider } from "../src/components/Toast";
import type {
  ChunkDetail,
  RayMessage,
  RunProvenance,
  StandingEvalRun,
} from "../src/lib/types";

describe("citation helpers", () => {
  it("extracts chunk ids in order, deduplicated", () => {
    expect(
      extractChunkCitations(
        "The total is $2,321.70 [chunk:c1] and again [chunk:c1], plus [chunk:c2].",
      ),
    ).toEqual(["c1", "c2"]);
    expect(extractChunkCitations("No citations here.")).toEqual([]);
  });

  it("rewrites citations as markdown links and leaves plain text alone", () => {
    expect(withCitationLinks("See [chunk:abc] for the invoice.")).toBe(
      "See [chunk abc](#chunk-abc) for the invoice.",
    );
    expect(withCitationLinks("Nothing to link.")).toBe("Nothing to link.");
  });
});

describe("standing-eval formatting", () => {
  const RUN: StandingEvalRun = {
    id: "run-1",
    engagement_id: "eng-1",
    status: "completed",
    case_count: 6,
    pass_count: 5,
    top_k: 5,
    answer_available: false,
    model_alias: "audit-primary",
    eval_mode: "champion",
    citation_precision: 0.9,
    citation_recall: 0.85,
    abstention_rate: 1.0,
    cost_per_task_usd: 0.007,
    latency_p50_ms: 1200,
    latency_p95_ms: 2400,
    by_query_type: {
      exact_number: { case_count: 3, retrieval_recall: 1, mean_citation_accuracy: null, pass_count: 3 },
      conceptual: { case_count: 3, retrieval_recall: 0.67, mean_citation_accuracy: null, pass_count: 2 },
    },
    rule_metrics: {
      rules: [
        { rule: "duplicate_payment", precision: 1, recall: 0.5, definitional: false },
        { rule: "threshold_structuring", precision: 0.545, recall: 1, definitional: false },
        { rule: "round_dollar", precision: 1, recall: 1, definitional: true },
      ],
      benford_fired: true,
      benford_mad: 0.04259423383041825,
    },
    cases: [],
    created_by: null,
    created_at: "2026-12-03T00:00:00Z",
  };

  it("formats scores as whole percents, with — for missing", () => {
    expect(formatScore(0.545)).toBe("55%");
    expect(formatScore(null)).toBe("—");
    expect(formatScore(undefined)).toBe("—");
  });

  it("parses the measured per-rule rows, flagging the definitional one", () => {
    const rows = standingRuleRows(RUN);
    expect(rows).toHaveLength(3);
    expect(rows[0]).toEqual({
      rule: "duplicate_payment",
      precision: 1,
      recall: 0.5,
      definitional: false,
    });
    expect(rows[2]?.definitional).toBe(true);
    expect(standingRuleRows(null)).toEqual([]);
  });

  it("renders the Benford observation, never as a scored rule", () => {
    const note = standingBenfordNote(RUN);
    expect(note).toContain("0.0426");
    expect(note).toContain("not scored");
    expect(standingBenfordNote({ ...RUN, rule_metrics: { benford_fired: false } })).toBeNull();
  });
});

const CHUNK: ChunkDetail = {
  chunk_id: "chunk-10461",
  document_id: "doc-meridian",
  engagement_id: "eng-1",
  text: "Invoice INV-10461 — Total Due $2,321.70.",
  char_start: 0,
  char_end: 40,
  unit_type: "invoice",
  unit_ref: "INV-10461",
  page_number: 1,
  line_start: 3,
  line_end: 5,
};

describe("ChunkDetailView", () => {
  it("highlights the cited span and shows unit, page and line provenance", () => {
    const html = renderToString(createElement(ChunkDetailView, { detail: CHUNK }));
    expect(html).toContain("citation-span");
    expect(html).toContain("Invoice INV-10461");
    expect(html).toContain("Unit: invoice INV-10461");
    expect(html).toContain("Page 1");
    expect(html).toContain("Lines 3–5");
  });
});

const PROVENANCE: RunProvenance = {
  run_id: "run-1",
  engagement_id: "eng-1",
  use_case: "investigate",
  status: "completed",
  task: "Check the Meridian duplicate",
  initiated_by: "user-1",
  created_at: "2026-12-03T00:00:00Z",
  steps: [],
  prompt_versions_used: { planner: "default-planner", retrieval: "stored-retrieval" },
  active_prompt_versions: {
    planner: { version: 1, version_id: "default-planner" },
  },
  guardrail_flags: [],
  hitl_decisions: [],
  evaluation_score: 0.9,
  ai_config_at_run_time: {
    model_primary: "primary-model",
    top_k: 5,
    guardrail_strictness: "standard",
    temperature: 0,
  },
  current_ai_config: { model_primary: "primary-model" },
  usage_since_run_start: {
    models: [],
    total_calls: 4,
    total_tokens: 1200,
    total_cost_usd: 0.003,
  },
  latest_standing_eval: { pass_count: 5, case_count: 6, created_at: "2026-12-03T00:00:00Z" },
};

describe("RunProvenanceView", () => {
  it("shows prompt versions, config snapshot, usage and the latest standing eval", () => {
    const html = renderToString(createElement(RunProvenanceView, { provenance: PROVENANCE }));
    expect(html).toContain("planner: default-planner");
    expect(html).toContain("retrieval: stored-retrieval");
    expect(html).toContain("model primary-model");
    expect(html).toContain("4 calls, 1200 tokens");
    expect(html).toContain("5/6 cases passed");
    expect(html).toContain("None yet");
  });
});

function queryClient() {
  return new QueryClient({ defaultOptions: { queries: { retry: false } } });
}

describe("EvaluationPanel standing + settings sections", () => {
  it("renders the standing-evaluation and AI-settings sections with their headings", () => {
    const client = queryClient();
    const html = renderToString(
      createElement(
        QueryClientProvider,
        { client },
        createElement(EvaluationPanel, { engagementId: "eng-1" }),
      ),
    );
    expect(html).toContain("Standing evaluation");
    expect(html).toContain("AI settings");
    expect(html).toContain("Loading test set…");
    expect(html).toContain("Loading AI settings…");
  });
});

describe("RayPanel clickable citations", () => {
  it("renders a citation as a chunk-viewer button and a provenance affordance", () => {
    const client = queryClient();
    const messages: RayMessage[] = [
      {
        id: "msg-1",
        engagement_id: "eng-1",
        user_id: "user-1",
        role: "assistant",
        message_type: "text",
        content: "The total is $2,321.70 [chunk:chunk-10461].",
        run_id: null,
        metadata: null,
        created_at: "2026-12-03T00:00:00Z",
      },
    ];
    client.setQueryData(["ray-messages", "eng-1"], messages);
    const html = renderToString(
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
    expect(html).toContain("citation-link");
    expect(html).toContain("chunk chunk-10461");
    expect(html).toContain("How was this made?");
  });
});
