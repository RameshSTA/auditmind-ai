/**
 * Audit wirings — the three BFF routes that existed with no browser caller
 * (data-quality reports, retrieval traces, experiment metrics) now have UI.
 * Rendered with `renderToString` and a seeded query cache, the repo's
 * component-test technique: the list endpoints must render their real rows.
 * (The detail sections and the log-metric form need a row click to open, so
 * they are verified by inspection — the URL and payload shape match the BFF
 * route and backend schema — and recorded in docs/engineering/PHASE1_AUDIT.md.)
 */
import { describe, expect, it } from "vitest";
import { renderToString } from "react-dom/server";
import { createElement } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { EvidencePanel } from "../src/components/EvidencePanel";
import { PipelinesPanel } from "../src/components/PipelinesPanel";
import { ToastProvider } from "../src/components/Toast";
import type {
  DataQualityReport,
  RetrievalTrace,
} from "../src/lib/types";

function client() {
  return new QueryClient({ defaultOptions: { queries: { retry: false } } });
}

function renderWithClient(queryClient: QueryClient, element: React.ReactElement) {
  return renderToString(
    createElement(
      QueryClientProvider,
      { client: queryClient },
      createElement(ToastProvider, null, element),
    ),
  );
}

describe("PipelinesPanel data quality reports", () => {
  it("renders the report list from the real endpoint shape", () => {
    const queryClient = client();
    queryClient.setQueryData(["pipeline-runs", "eng-1", false], []);
    queryClient.setQueryData(["embedding-jobs", "eng-1"], []);
    const report: DataQualityReport = {
      id: "rep-1",
      engagement_id: "eng-1",
      batch_id: "batch-abcdef01",
      total_records: 170,
      error_count: 2,
      warning_count: 5,
      is_valid: false,
      issues: [
        {
          record_index: 3,
          field: "amount",
          code: "invalid_number",
          severity: "error",
          message: "Amount is not a number.",
        },
      ],
      created_by: "user-1",
      created_at: "2026-12-03T00:00:00Z",
    };
    queryClient.setQueryData(["data-quality-reports", "eng-1"], [report]);

    const html = renderWithClient(
      queryClient,
      createElement(PipelinesPanel, { engagementId: "eng-1" }),
    );
    expect(html).toContain("Data quality reports");
    expect(html).toContain("batch-ab");
    expect(html).toContain("170");
    expect(html).not.toContain("No data quality reports yet");
  });

  it("renders the honest empty state when there are no reports", () => {
    const queryClient = client();
    queryClient.setQueryData(["pipeline-runs", "eng-1", false], []);
    queryClient.setQueryData(["embedding-jobs", "eng-1"], []);
    queryClient.setQueryData(["data-quality-reports", "eng-1"], []);

    const html = renderWithClient(
      queryClient,
      createElement(PipelinesPanel, { engagementId: "eng-1" }),
    );
    expect(html).toContain("No data quality reports yet");
  });
});

describe("EvidencePanel retrieval traces", () => {
  it("renders the trace list from the real endpoint shape", () => {
    const queryClient = client();
    queryClient.setQueryData(["documents", "eng-1"], []);
    const trace: RetrievalTrace = {
      trace_id: "trace-1",
      engagement_id: "eng-1",
      query: "duplicate payments to Meridian",
      top_k: 10,
      rerank: true,
      reranker: "cross-encoder",
      keyword: [{ chunk_id: "chunk-1", score: 0.9 }],
      semantic: [{ chunk_id: "chunk-1", score: 0.8 }],
      fused: [{ chunk_id: "chunk-1", score: 0.85 }],
      reranked: [{ chunk_id: "chunk-1", score: 0.95 }],
      created_by: "user-1",
      created_at: "2026-12-03T00:00:00Z",
    };
    queryClient.setQueryData(["retrieval-traces", "eng-1"], [trace]);

    const html = renderWithClient(
      queryClient,
      createElement(EvidencePanel, { engagementId: "eng-1" }),
    );
    expect(html).toContain("Retrieval traces");
    expect(html).toContain("duplicate payments to Meridian");
    expect(html).toContain("cross-encoder");
  });

  it("renders the honest empty state when there are no traces", () => {
    const queryClient = client();
    queryClient.setQueryData(["documents", "eng-1"], []);
    queryClient.setQueryData(["retrieval-traces", "eng-1"], []);

    const html = renderWithClient(
      queryClient,
      createElement(EvidencePanel, { engagementId: "eng-1" }),
    );
    expect(html).toContain("No retrieval traces yet");
  });
});
