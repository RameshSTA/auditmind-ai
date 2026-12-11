/**
 * Pure layout for the catalog lineage graph — no DOM, no React, so it is unit-testable.
 * Nodes are placed in columns by topological depth (sources first), rows stacked
 * top-to-bottom within a column. Node boxes are 180×44; columns are 220px apart,
 * rows 64px apart, with a 24px margin.
 */
import type { LineageEdge, LineageGraph, LineageNode } from "@/lib/types";

export interface LaidOutNode extends LineageNode {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface LaidOutEdge {
  source: LineageEdge;
  x1: number;
  y1: number;
  x2: number;
  y2: number;
  labelX: number;
  labelY: number;
}

export interface LineageLayout {
  nodes: LaidOutNode[];
  edges: LaidOutEdge[];
  width: number;
  height: number;
}

const NODE_WIDTH = 180;
const NODE_HEIGHT = 44;
const COLUMN_GAP = 220;
const ROW_GAP = 64;
const MARGIN = 24;

export function layoutLineageGraph(graph: LineageGraph): LineageLayout {
  // Column = longest path from any source (a node with no incoming edge is column 0).
  const incoming = new Map<string, string[]>();
  for (const node of graph.nodes) incoming.set(node.id, []);
  for (const edge of graph.edges) {
    incoming.get(edge.target)?.push(edge.source);
  }
  const column = new Map<string, number>();
  const visit = (id: string, seen: Set<string>): number => {
    const known = column.get(id);
    if (known !== undefined) return known;
    if (seen.has(id)) return 0; // a cycle cannot happen in lineage, but never loop forever
    seen.add(id);
    const parents = incoming.get(id) ?? [];
    const depth = parents.length === 0 ? 0 : 1 + Math.max(...parents.map((p) => visit(p, seen)));
    column.set(id, depth);
    return depth;
  };
  for (const node of graph.nodes) visit(node.id, new Set());

  const byColumn = new Map<number, LineageNode[]>();
  for (const node of graph.nodes) {
    const col = column.get(node.id) ?? 0;
    const rows = byColumn.get(col) ?? [];
    rows.push(node);
    byColumn.set(col, rows);
  }

  const laidOut: LaidOutNode[] = [];
  const position = new Map<string, { x: number; y: number }>();
  let maxColumn = 0;
  let maxRows = 0;
  for (const [col, rows] of [...byColumn.entries()].sort(([a], [b]) => a - b)) {
    maxColumn = Math.max(maxColumn, col);
    maxRows = Math.max(maxRows, rows.length);
    rows.forEach((node, row) => {
      const x = MARGIN + col * COLUMN_GAP;
      const y = MARGIN + row * ROW_GAP;
      laidOut.push({ ...node, x, y, width: NODE_WIDTH, height: NODE_HEIGHT });
      position.set(node.id, { x, y });
    });
  }

  const edges: LaidOutEdge[] = graph.edges
    .map((edge) => {
      const from = position.get(edge.source);
      const to = position.get(edge.target);
      if (!from || !to) return null;
      const x1 = from.x + NODE_WIDTH;
      const y1 = from.y + NODE_HEIGHT / 2;
      const x2 = to.x;
      const y2 = to.y + NODE_HEIGHT / 2;
      return {
        source: edge,
        x1,
        y1,
        x2,
        y2,
        labelX: (x1 + x2) / 2,
        labelY: (y1 + y2) / 2 - 6,
      };
    })
    .filter((edge): edge is LaidOutEdge => edge !== null);

  return {
    nodes: laidOut,
    edges,
    width: MARGIN * 2 + maxColumn * COLUMN_GAP + NODE_WIDTH,
    height: MARGIN * 2 + Math.max(maxRows - 1, 0) * ROW_GAP + NODE_HEIGHT,
  };
}
