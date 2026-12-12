/**
 * Wave 7 — MultimodalPanel presentational views, rendered with `renderToString`
 * (the same technique the other component tests use). The data-fetching
 * `MultimodalPanel` wrapper is not rendered here; these cover what it shows
 * once data arrives: tables as tables, bounding boxes on hover, per-field
 * confidence with the source snippet beside every value, vision second
 * readings and disagreements, the review queue, and the parser-backend
 * status with the pilot-honesty note.
 */
import { describe, expect, it } from "vitest";
import { renderToString } from "react-dom/server";
import { createElement } from "react";

import {
  ExtractionFieldsView,
  LayoutTableView,
  PageLayoutView,
  ParserBackendsView,
  ReviewQueueView,
  VisionReadingsView,
} from "../src/components/MultimodalPanel";
import type {
  DocumentExtraction,
  LayoutPage,
  LayoutTable,
  ParseReviewItem,
  ParserBackends,
  VisionReading,
} from "../src/lib/types";

const BBOX = { page_number: 1, x0: 0.06, y0: 0.1, x1: 0.5, y1: 0.14 };

const INVOICE_TABLE: LayoutTable = {
  bbox: { page_number: 1, x0: 0.06, y0: 0.3, x1: 0.94, y1: 0.5 },
  confidence: 0.97,
  header_rows: 1,
  rows: [
    [
      {
        row: 0,
        col: 0,
        text: "CHARGES FOR OCTOBER 2026",
        bbox: BBOX,
        confidence: 0.97,
        is_merged_header: true,
        is_empty: false,
        is_chart_estimate: false,
      },
    ],
    [
      {
        row: 1,
        col: 0,
        text: "Freight",
        bbox: BBOX,
        confidence: 0.97,
        is_merged_header: false,
        is_empty: false,
        is_chart_estimate: false,
      },
      {
        row: 1,
        col: 1,
        text: "",
        bbox: BBOX,
        confidence: 0.0,
        is_merged_header: false,
        is_empty: true,
        is_chart_estimate: false,
      },
      {
        row: 1,
        col: 2,
        text: "2,321.70",
        bbox: BBOX,
        confidence: 0.97,
        is_merged_header: false,
        is_empty: false,
        is_chart_estimate: false,
      },
    ],
    [
      {
        row: 2,
        col: 0,
        text: "Projected revenue",
        bbox: BBOX,
        confidence: 0.88,
        is_merged_header: false,
        is_empty: false,
        is_chart_estimate: true,
      },
      {
        row: 2,
        col: 1,
        text: "",
        bbox: BBOX,
        confidence: 0.0,
        is_merged_header: false,
        is_empty: true,
        is_chart_estimate: false,
      },
      {
        row: 2,
        col: 2,
        text: "9,400",
        bbox: BBOX,
        confidence: 0.88,
        is_merged_header: false,
        is_empty: false,
        is_chart_estimate: true,
      },
    ],
  ],
};

const PAGE: LayoutPage = {
  page_number: 1,
  source: "native_text",
  text: "MERIDIAN LOGISTICS INC. Freight 2,321.70",
  blocks: [
    {
      kind: "paragraph",
      text: "MERIDIAN LOGISTICS INC.",
      bbox: BBOX,
      confidence: 0.99,
      char_start: 0,
      char_end: 24,
    },
    {
      kind: "table",
      text: "Freight 2,321.70",
      bbox: { page_number: 1, x0: 0.06, y0: 0.3, x1: 0.94, y1: 0.5 },
      confidence: 0.97,
      char_start: 25,
      char_end: 40,
    },
  ],
  tables: [INVOICE_TABLE],
  mean_confidence: 0.98,
  handwriting: "none",
};

const EXTRACTION: DocumentExtraction = {
  document_id: "doc-1",
  document_type: "invoice",
  routing: "auto_post",
  routing_reasons: ["confidence high"],
  verified: true,
  reconciliation_passed: true,
  reconciliation_failures: [],
  fields: { invoice_number: "INV-10456", total: "2321.70" },
  field_confidences: { invoice_number: 0.98, total: 0.97 },
  field_sources: {
    invoice_number: {
      page_number: 1,
      bbox: BBOX,
      text: "Invoice Number: INV-10456",
      block_kind: "paragraph",
      is_handwriting: false,
      is_chart_estimate: false,
      routing: "auto_post",
    },
    total: {
      page_number: 1,
      bbox: BBOX,
      text: "Total 2,321.70",
      block_kind: "table",
      is_handwriting: false,
      is_chart_estimate: false,
      routing: "auto_post",
    },
  },
  line_items: [],
  created_at: "2026-12-03T00:00:00Z",
};

const READINGS: VisionReading[] = [
  {
    id: "vr-1",
    document_id: "doc-1",
    page_number: 2,
    status: "completed",
    model_alias: "audit-long-doc",
    llm_used: true,
    is_second_reading: true,
    first_text: "Total 2,321.70",
    second_text: "Total 2,321.10",
    disagreements: [
      {
        field_or_region: "page 2, line 4",
        first_value: "2,321.70",
        second_value: "2,321.10",
        note: "differs",
      },
    ],
    note: "Second reading complete.",
    created_at: "2026-12-03T00:00:00Z",
  },
];

const QUEUE: ParseReviewItem[] = [
  {
    id: "ri-1",
    document_id: "doc-1",
    engagement_id: "eng-1",
    item_kind: "field",
    field_name: "handwritten_total",
    reason: "handwriting",
    confidence: 0.62,
    snippet: {
      page_number: 3,
      bbox: BBOX,
      text: "Total 2,321.70",
      block_kind: "paragraph",
    },
    status: "pending",
    resolution: null,
    resolved_by: null,
    created_at: "2026-12-03T00:00:00Z",
    resolved_at: null,
  },
];

const BACKENDS: ParserBackends = {
  backends: [
    {
      backend: "local",
      active: true,
      configured: true,
      detail: "Bundled parser — needs nothing.",
    },
    {
      backend: "llamaparse",
      active: false,
      configured: false,
      detail: "Set LLAMAPARSE_API_KEY and MULTIMODAL_PARSER_BACKEND=llamaparse.",
    },
  ],
  vision: {
    enabled: false,
    model_alias: "audit-long-doc",
    fallback_alias: "audit-primary",
    threshold: 0.8,
    gateway_configured: false,
    note: "Vision second reader is disabled.",
  },
};

describe("MultimodalPanel views", () => {
  it("renders a page layout with tables as tables and merged headers", () => {
    const html = renderToString(createElement(PageLayoutView, { page: PAGE }));
    expect(html).toContain("Page 1");
    expect(html).toContain("CHARGES FOR OCTOBER 2026");
    expect(html).toContain("Freight");
    expect(html).toContain("2,321.70");
    expect(html).toContain("(empty)");
    expect(html).toContain("Hover a box");
  });

  it("flags chart-estimated cells as estimates, never facts", () => {
    const html = renderToString(
      createElement(LayoutTableView, { table: INVOICE_TABLE, tableIndex: 0 }),
    );
    expect(html).toContain("Projected revenue");
    expect(html).toContain("(estimate — not a fact)");
  });

  it("shows the source snippet beside every extracted value", () => {
    const html = renderToString(
      createElement(ExtractionFieldsView, { extraction: EXTRACTION }),
    );
    expect(html).toContain("invoice_number");
    expect(html).toContain("INV-10456");
    expect(html).toContain("Invoice Number: INV-10456");
    expect(html).toContain("Total 2,321.70");
    expect(html).toContain("98%");
  });

  it("labels vision results as a second reading, never ground truth", () => {
    const html = renderToString(
      createElement(VisionReadingsView, { readings: READINGS }),
    );
    expect(html).toContain("Second reading — not ground truth");
    expect(html).toContain("audit-long-doc");
    expect(html).toContain("2,321.70");
    expect(html).toContain("2,321.10");
    expect(html).toContain("page 2, line 4");
  });

  it("renders the review queue with reasons and a resolve action", () => {
    const html = renderToString(
      createElement(ReviewQueueView, {
        items: QUEUE,
        onResolve: () => {},
        resolvingId: null,
      }),
    );
    expect(html).toContain("handwritten_total");
    expect(html).toContain("Handwriting");
    expect(html).toContain("Total 2,321.70");
    expect(html).toContain("Resolve");
  });

  it("reports parser backends and the pilot-honesty note, with no accuracy figure", () => {
    const html = renderToString(
      createElement(ParserBackendsView, { status: BACKENDS }),
    );
    expect(html).toContain("llamaparse");
    expect(html).toContain("LLAMAPARSE_API_KEY");
    expect(html).toContain("audit-long-doc");
    expect(html).toContain("pilot on the client");
    // The note says a pilot is required *before promising accuracy* — it must
    // never carry a number of its own.
    expect(html).not.toContain("98% accurate");
    expect(html).not.toContain("99% accurate");
  });
});
