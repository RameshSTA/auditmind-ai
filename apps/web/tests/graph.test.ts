/**
 * Tests for the knowledge-graph layout (`src/lib/graph.ts`) — the pure
 * deterministic force-directed layout behind KnowledgeGraphCanvas. The graph
 * itself is computed by the API from real data; these tests pin the geometry:
 * every node inside the canvas, edges only between laid-out nodes, and the
 * same input always drawing the same picture.
 */
import { describe, expect, test } from "vitest";

import {
  graphNodeFill,
  graphNodeRadius,
  layoutKnowledgeGraph,
} from "../src/lib/graph";
import type { KnowledgeGraph } from "../src/lib/types";

const SAMPLE: KnowledgeGraph = {
  nodes: [
    { id: "vendor:1", type: "vendor", label: "Acme Corp", risk: "high", detail: {} },
    { id: "vendor:2", type: "vendor", label: "Meridian Supplies", risk: "critical", detail: {} },
    { id: "txn:1", type: "transaction", label: "INV-10456", risk: "high", detail: {} },
    { id: "txn:2", type: "transaction", label: "INV-10461", risk: "critical", detail: {} },
    { id: "doc:1", type: "document", label: "invoice.pdf", risk: null, detail: {} },
    { id: "finding:1", type: "finding", label: "Duplicate payment", risk: "critical", detail: {} },
  ],
  edges: [
    { source: "vendor:1", target: "txn:1", label: "paid", weight: 1 },
    { source: "vendor:2", target: "txn:2", label: "paid", weight: 1 },
    { source: "doc:1", target: "finding:1", label: "cited by", weight: 1 },
    { source: "txn:1", target: "finding:1", label: "flagged in", weight: 1 },
  ],
  source: "neo4j",
  truncated: false,
  total_nodes: 6,
  counts: { vendor: 2, transaction: 2, document: 1, finding: 1 },
};

describe("layoutKnowledgeGraph", () => {
  test("lays out every node inside the canvas, with finite coordinates", () => {
    const layout = layoutKnowledgeGraph(SAMPLE, 900, 520);
    expect(layout.nodes).toHaveLength(6);
    for (const node of layout.nodes) {
      expect(Number.isFinite(node.x)).toBe(true);
      expect(Number.isFinite(node.y)).toBe(true);
      expect(node.x).toBeGreaterThanOrEqual(0);
      expect(node.x).toBeLessThanOrEqual(900);
      expect(node.y).toBeGreaterThanOrEqual(0);
      expect(node.y).toBeLessThanOrEqual(520);
    }
  });

  test("is deterministic — the same graph draws the same picture", () => {
    const first = layoutKnowledgeGraph(SAMPLE, 900, 520);
    const second = layoutKnowledgeGraph(SAMPLE, 900, 520);
    expect(second.nodes).toEqual(first.nodes);
    expect(second.edges).toEqual(first.edges);
  });

  test("keeps every edge between two laid-out nodes (no dangling edges)", () => {
    const layout = layoutKnowledgeGraph(SAMPLE, 900, 520);
    expect(layout.edges).toHaveLength(4);
    const ids = new Set(layout.nodes.map((n) => n.id));
    for (const edge of layout.edges) {
      expect(ids.has(edge.edge.source)).toBe(true);
      expect(ids.has(edge.edge.target)).toBe(true);
    }
  });

  test("drops an edge whose endpoint was capped out of the graph", () => {
    const layout = layoutKnowledgeGraph(
      {
        ...SAMPLE,
        nodes: SAMPLE.nodes.slice(0, 2),
        total_nodes: 2,
        counts: { vendor: 2 },
      },
      900,
      520,
    );
    expect(layout.edges).toHaveLength(0);
  });

  test("an empty graph lays out to nothing", () => {
    const layout = layoutKnowledgeGraph(
      { nodes: [], edges: [], source: "neo4j", truncated: false, total_nodes: 0, counts: {} },
      900,
      520,
    );
    expect(layout.nodes).toEqual([]);
    expect(layout.edges).toEqual([]);
  });

  test("connected nodes end up closer than the canvas diagonal allows at random", () => {
    const layout = layoutKnowledgeGraph(SAMPLE, 900, 520);
    const byId = new Map(layout.nodes.map((n) => [n.id, n]));
    for (const edge of layout.edges) {
      const a = byId.get(edge.edge.source) ?? { x: 0, y: 0 };
      const b = byId.get(edge.edge.target) ?? { x: 0, y: 0 };
      const dist = Math.hypot(a.x - b.x, a.y - b.y);
      // The layout pulls edge endpoints together; none may be flung to opposite
      // corners of the canvas (the diagonal is ~1040 units).
      expect(dist).toBeLessThan(700);
    }
  });
});

describe("graphNodeFill / graphNodeRadius", () => {
  test("fills by risk severity, neutral when unrated", () => {
    expect(graphNodeFill({ id: "a", type: "finding", label: "x", risk: "critical", detail: {} })).toBe("#d93025");
    expect(graphNodeFill({ id: "a", type: "finding", label: "x", risk: "high", detail: {} })).toBe("#b8860b");
    expect(graphNodeFill({ id: "a", type: "finding", label: "x", risk: "low", detail: {} })).toBe("#1a7f37");
    expect(graphNodeFill({ id: "a", type: "document", label: "x", risk: null, detail: {} })).toBe(
      "rgb(var(--ink-secondary))",
    );
  });

  test("vendors draw larger than the other node types", () => {
    const vendor = graphNodeRadius({ id: "a", type: "vendor", label: "x", risk: null, detail: {} });
    const other = graphNodeRadius({ id: "b", type: "document", label: "x", risk: null, detail: {} });
    expect(vendor).toBeGreaterThan(other);
  });
});
