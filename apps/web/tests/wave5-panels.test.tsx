/**
 * Wave 5 panel tests — rendered with `renderToString`, the same technique
 * the other component tests use (no @testing-library in this repo). Each
 * panel is given `initialData`, so what is asserted is the rendering of
 * real payloads: the summarised reasoning trace (never raw
 * chain-of-thought), subagent verdicts including a challenge, skill
 * versions and steps, MCP servers / allow-list / call log, and the
 * published constitution.
 */
import { describe, expect, it } from "vitest";
import { renderToString } from "react-dom/server";
import { createElement, type ReactElement } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { ConstitutionPanel } from "../src/components/ConstitutionPanel";
import { McpPanel } from "../src/components/McpPanel";
import { ReasoningTracePanel } from "../src/components/ReasoningTracePanel";
import { SkillsLibraryPanel } from "../src/components/SkillsLibraryPanel";
import { SubagentActivityPanel } from "../src/components/SubagentActivityPanel";
import { ToastProvider } from "../src/components/Toast";
import type {
  ConstitutionPublication,
  ExternalMcpServer,
  McpCallLogEntry,
  McpServerSummary,
  ReasoningTrace,
  SkillPack,
  SubagentActivity,
} from "../src/lib/types";

function render(element: ReactElement): string {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const html = renderToString(
    createElement(
      QueryClientProvider,
      { client },
      createElement(ToastProvider, null, element),
    ),
  );
  // React inserts `<!-- -->` separators between JSX text and expressions;
  // strip them so assertions match the text a user actually sees.
  return html.replaceAll("<!-- -->", "");
}

const TRACE: ReasoningTrace = {
  id: "trace-1",
  engagement_id: "eng-1",
  run_id: "run-1",
  finding_id: "finding-1",
  step_name: "guardrail_out",
  effort: "medium",
  model_alias: "audit-primary",
  considered: ["step: retrieval", "evidence chunk c1"],
  ruled_out: [{ claim: "duplicate payment", reason: "amounts differ" }],
  confidence: 0.8,
  what_would_change: "A second matching invoice.",
  summary: "The payment matches one invoice only.",
  thinking_tokens: 4096,
  abstained: false,
  created_at: "2026-12-03T09:00:00Z",
};

const ABSTAINED_TRACE: ReasoningTrace = {
  ...TRACE,
  id: "trace-2",
  step_name: "retrieval",
  confidence: 0.2,
  abstained: true,
  summary: "No passage supports an answer — abstaining.",
};

const ACTIVITIES: SubagentActivity[] = [
  {
    id: "act-1",
    engagement_id: "eng-1",
    run_id: "run-1",
    role: "explorer",
    model_alias: "audit-cheap",
    task: "Explore duplicate payments.",
    summary: "Explored: one invoice found.",
    verdict: "agree",
    confidence: 0.9,
    challenge_notes: null,
    created_at: "2026-12-03T09:00:00Z",
  },
  {
    id: "act-2",
    engagement_id: "eng-1",
    run_id: "run-1",
    role: "reviewer",
    model_alias: "audit-primary",
    task: "Challenge the draft finding.",
    summary: "The draft overstates the evidence.",
    verdict: "challenge",
    confidence: 0.75,
    challenge_notes: "The draft finding as written is not supported.",
    created_at: "2026-12-03T09:01:00Z",
  },
];

const PACKS: SkillPack[] = [
  {
    id: "pack-1",
    name: "vendor-payments",
    title: "Vendor payments",
    description: "Test vendor payments for duplicates and fraud.",
    version: 1,
    status: "active",
    steps: [
      {
        title: "Duplicate scan",
        instruction: "Scan for duplicate payments.",
        checks: ["Same amount, same vendor, same date"],
      },
    ],
    expected_evidence: ["Vendor ledger", "Bank statements"],
    created_at: "2026-12-03T09:00:00Z",
  },
];

const SERVERS: McpServerSummary[] = [
  {
    name: "ledger",
    description: "Read access to the engagement ledger.",
    tools: ["list_transactions", "propose_finding_draft"],
  },
];

const EXTERNAL: ExternalMcpServer[] = [
  {
    id: "ext-1",
    name: "SharePoint",
    url: "https://sharepoint.example.com/mcp",
    status: "active",
    added_by: "user-1",
    added_at: "2026-12-03T09:00:00Z",
  },
];

const CALL_LOG: McpCallLogEntry[] = [
  {
    id: "call-1",
    server_name: "ledger",
    tool_name: "list_transactions",
    engagement_id: "eng-1",
    caller_id: "user-1",
    status: "succeeded",
    duration_ms: 42,
    arguments: { limit: 50 },
    result_summary: "returned: transactions",
    error: null,
    created_at: "2026-12-03T09:00:00Z",
  },
];

const CONSTITUTION: ConstitutionPublication = {
  id: "const-1",
  version: 1,
  title: "Audit Constitution",
  content: "# Audit Constitution — version 1\n\nGround every claim.",
  principles: [
    "Ground every claim",
    "Abstain when unsure",
    "Never post without approval",
    "Disclose uncertainty",
    "Never fabricate a citation",
    "Protect privacy",
    "The human auditor decides",
  ],
  enforced_by: [
    "System prompt",
    "Judge",
    "Deterministic hooks",
    "Human sign-off",
  ],
  published_at: "2026-12-03T09:00:00Z",
};

describe("ReasoningTracePanel", () => {
  it("shows the 'How did Ray reason' toggle with the trace count", () => {
    const html = render(
      createElement(ReasoningTracePanel, {
        engagementId: "eng-1",
        findingId: "finding-1",
        initialData: [TRACE, ABSTAINED_TRACE],
      }),
    );
    expect(html).toContain("How did Ray reason about this?");
    expect(html).toContain("(2)");
  });

  it("renders the summarised trace: considered, ruled out, confidence", () => {
    const html = render(
      createElement(ReasoningTracePanel, {
        engagementId: "eng-1",
        findingId: "finding-1",
        initialData: [TRACE],
        defaultOpen: true,
      }),
    );
    expect(html).toContain("The payment matches one invoice only.");
    expect(html).toContain("evidence chunk c1");
    expect(html).toContain("duplicate payment");
    expect(html).toContain("amounts differ");
    expect(html).toContain("confidence 80%");
    expect(html).toContain("A second matching invoice.");
  });

  it("renders an abstained trace as abstained, not as a confidence", () => {
    const html = render(
      createElement(ReasoningTracePanel, {
        engagementId: "eng-1",
        findingId: "finding-1",
        initialData: [ABSTAINED_TRACE],
        defaultOpen: true,
      }),
    );
    expect(html).toContain("abstained");
    expect(html).toContain("No passage supports an answer — abstaining.");
    expect(html).not.toContain("confidence 20%");
  });
});

describe("SubagentActivityPanel", () => {
  it("renders explorer agreement and a reviewer challenge", () => {
    const html = render(
      createElement(SubagentActivityPanel, {
        engagementId: "eng-1",
        runId: "run-1",
        initialData: ACTIVITIES,
      }),
    );
    expect(html).toContain("explorer");
    expect(html).toContain("audit-cheap");
    expect(html).toContain("reviewer");
    expect(html).toContain("challenge");
    expect(html).toContain("The draft finding as written is not supported.");
  });

  it("renders the honest empty state", () => {
    const html = render(
      createElement(SubagentActivityPanel, {
        engagementId: "eng-1",
        runId: "run-1",
        initialData: [],
      }),
    );
    expect(html).toContain("No subagent activity on this run yet.");
  });
});

describe("SkillsLibraryPanel", () => {
  it("renders packs with name, version, and status", () => {
    const html = render(
      createElement(SkillsLibraryPanel, { initialData: PACKS }),
    );
    expect(html).toContain("Vendor payments");
    expect(html).toContain("vendor-payments");
    expect(html).toContain("v1");
    expect(html).toContain("active");
    expect(html).toContain("Show steps");
  });

  it("renders the honest empty state", () => {
    const html = render(
      createElement(SkillsLibraryPanel, { initialData: [] }),
    );
    expect(html).toContain("No skills published yet.");
  });
});

describe("McpPanel", () => {
  it("renders servers, the allow-list, and the call log", () => {
    const html = render(
      createElement(McpPanel, {
        engagementId: "eng-1",
        initialServers: SERVERS,
        initialExternalServers: EXTERNAL,
        initialCallLog: CALL_LOG,
      }),
    );
    expect(html).toContain("ledger");
    expect(html).toContain("propose_finding_draft");
    expect(html).toContain("SharePoint");
    expect(html).toContain("https://sharepoint.example.com/mcp");
    expect(html).toContain("list_transactions");
    expect(html).toContain("succeeded");
    expect(html).toContain("returned: transactions");
  });

  it("renders the honest empty states", () => {
    const html = render(
      createElement(McpPanel, {
        engagementId: "eng-1",
        initialServers: [],
        initialExternalServers: [],
        initialCallLog: [],
      }),
    );
    expect(html).toContain("No external MCP servers allow-listed.");
    expect(html).toContain("No MCP calls recorded for this engagement yet.");
  });
});

describe("ConstitutionPanel", () => {
  it("renders the principles, enforcement, and full text", () => {
    const html = render(
      createElement(ConstitutionPanel, { initialData: CONSTITUTION }),
    );
    expect(html).toContain("Audit Constitution");
    expect(html).toContain("Ground every claim");
    expect(html).toContain("Never fabricate a citation");
    expect(html).toContain("Deterministic hooks");
    expect(html).toContain("Human sign-off");
    expect(html).toContain("version 1");
  });
});
