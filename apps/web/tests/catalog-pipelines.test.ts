/**
 * Tests for the Phase 2 catalog lineage layout — the pure function behind the
 * CatalogPanel's SVG graph. The graph itself is computed by the API from the
 * real edges; this only pins the geometry.
 */
import { describe, expect, test } from "vitest";

import { layoutLineageGraph } from "../src/lib/catalog";
import type { LineageGraph } from "../src/lib/types";

const ENGAGEMENT_GRAPH: LineageGraph = {
  nodes: [
    { id: "documents", type: "dataset", label: "Evidence documents", count: 3 },
    { id: "chunks", type: "dataset", label: "Chunks", count: 12 },
    { id: "embeddings", type: "dataset", label: "Chunk embeddings", count: 12 },
    { id: "transactions", type: "dataset", label: "Transactions", count: 5 },
    { id: "anomalies", type: "dataset", label: "Anomalies", count: 1 },
    { id: "findings", type: "dataset", label: "Findings", count: 2 },
  ],
  edges: [
    { source: "documents", target: "chunks", label: "chunked into", count: 12 },
    { source: "chunks", target: "embeddings", label: "embedded as", count: 12 },
    { source: "chunks", target: "findings", label: "cited by", count: 2 },
    { source: "transactions", target: "anomalies", label: "flagged as", count: 1 },
  ],
};

describe("layoutLineageGraph", () => {
  test("places sources in column 0 and downstream nodes by depth", () => {
    const layout = layoutLineageGraph(ENGAGEMENT_GRAPH);
    const byId = new Map(layout.nodes.map((n) => [n.id, n]));
    expect(byId.get("documents")?.x).toBe(24);
    expect(byId.get("transactions")?.x).toBe(24);
    expect(byId.get("chunks")?.x).toBe(24 + 220);
    expect(byId.get("anomalies")?.x).toBe(24 + 220);
    expect(byId.get("embeddings")?.x).toBe(24 + 440);
    expect(byId.get("findings")?.x).toBe(24 + 440);
    // Two sources share column 0, stacked in rows.
    expect(byId.get("documents")?.y).toBe(24);
    expect(byId.get("transactions")?.y).toBe(24 + 64);
  });

  test("sizes the canvas to the laid-out grid", () => {
    const layout = layoutLineageGraph(ENGAGEMENT_GRAPH);
    expect(layout.width).toBe(24 * 2 + 2 * 220 + 180);
    expect(layout.height).toBe(24 * 2 + 64 + 44);
  });

  test("edge endpoints sit on the node box edges, label centred between them", () => {
    const layout = layoutLineageGraph(ENGAGEMENT_GRAPH);
    const edge = layout.edges.find(
      (e) => e.source.source === "documents" && e.source.target === "chunks",
    );
    expect(edge).toBeDefined();
    expect(edge!.x1).toBe(24 + 180);
    expect(edge!.x2).toBe(24 + 220);
    expect(edge!.y1).toBe(24 + 22);
    expect(edge!.y2).toBe(24 + 22);
    expect(edge!.labelX).toBe((edge!.x1 + edge!.x2) / 2);
  });

  test("drops edges whose endpoints are missing instead of crashing", () => {
    const layout = layoutLineageGraph({
      nodes: [{ id: "a", type: "dataset", label: "A", count: 1 }],
      edges: [{ source: "a", target: "ghost", label: "into", count: 1 }],
    });
    expect(layout.edges.length).toBe(0);
    expect(layout.nodes.length).toBe(1);
  });

  test("a cyclic graph terminates", () => {
    const layout = layoutLineageGraph({
      nodes: [
        { id: "a", type: "dataset", label: "A", count: 1 },
        { id: "b", type: "dataset", label: "B", count: 1 },
      ],
      edges: [
        { source: "a", target: "b", label: "to", count: 1 },
        { source: "b", target: "a", label: "back", count: 1 },
      ],
    });
    expect(layout.nodes.length).toBe(2);
    expect(layout.edges.length).toBe(2);
  });

  test("an empty graph is an empty canvas", () => {
    const layout = layoutLineageGraph({ nodes: [], edges: [] });
    expect(layout.nodes.length).toBe(0);
    expect(layout.edges.length).toBe(0);
    expect(layout.width).toBe(24 * 2 + 180);
    expect(layout.height).toBe(24 * 2 + 44);
  });
});
