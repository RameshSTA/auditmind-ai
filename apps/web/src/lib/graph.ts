/**
 * Pure layout for the animated knowledge graph — no DOM, no React, so it is
 * unit-testable (see tests/graph.test.ts).
 *
 * A small deterministic force-directed layout (Fruchterman–Reingold): nodes
 * repel each other, edges pull their endpoints together, everything drifts
 * gently toward the centre. Deterministic — the seed is a hash of the sorted
 * node ids — so the same engagement draws the same graph on every load, and a
 * screenshot of the graph is reproducible. No dependency: the sample data caps
 * at 200 nodes, and 140 iterations over ≤200 nodes is a one-time ~millisecond
 * cost, not a reason to ship a graph library.
 */
import type { KnowledgeGraph, KnowledgeGraphEdge, KnowledgeGraphNode } from "@/lib/types";

export interface LaidOutGraphNode extends KnowledgeGraphNode {
  x: number;
  y: number;
}

export interface LaidOutGraphEdge {
  edge: KnowledgeGraphEdge;
  x1: number;
  y1: number;
  x2: number;
  y2: number;
}

export interface GraphLayout {
  nodes: LaidOutGraphNode[];
  edges: LaidOutGraphEdge[];
  width: number;
  height: number;
}

export const GRAPH_NODE_TYPES: readonly string[] = [
  "document",
  "vendor",
  "transaction",
  "finding",
];

/** Fill colour for a node: its risk severity where the data scores it, neutral otherwise. */
export function graphNodeFill(node: KnowledgeGraphNode): string {
  switch (node.risk) {
    case "critical":
      return "#d93025";
    case "high":
    case "medium":
      return "#b8860b";
    case "low":
      return "#1a7f37";
    default:
      return "rgb(var(--ink-secondary))";
  }
}

/** Radius: vendors (the hubs) draw slightly larger than the rest. */
export function graphNodeRadius(node: KnowledgeGraphNode): number {
  return node.type === "vendor" ? 15 : 12;
}

function hashSeed(ids: readonly string[]): number {
  let hash = 2166136261;
  for (const id of ids) {
    for (let i = 0; i < id.length; i++) {
      hash ^= id.charCodeAt(i);
      hash = Math.imul(hash, 16777619);
    }
  }
  return hash >>> 0;
}

function mulberry32(seed: number): () => number {
  let state = seed;
  return () => {
    state |= 0;
    state = (state + 0x6d2b79f5) | 0;
    let t = Math.imul(state ^ (state >>> 15), 1 | state);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

export function layoutKnowledgeGraph(
  graph: KnowledgeGraph,
  width: number,
  height: number,
): GraphLayout {
  const empty: GraphLayout = { nodes: [], edges: [], width, height };
  if (graph.nodes.length === 0) return empty;

  const random = mulberry32(hashSeed(graph.nodes.map((n) => n.id).sort()));
  const margin = 48;
  const cx = width / 2;
  const cy = height / 2;
  const radius = Math.min(width, height) / 2 - margin;

  // Start on a ring, grouped by type so the four kinds read as clusters, with a
  // seeded jitter so two nodes never start exactly on top of each other.
  const positions = new Map<string, { x: number; y: number }>();
  const byType = new Map<string, KnowledgeGraphNode[]>();
  for (const node of graph.nodes) {
    const group = byType.get(node.type) ?? [];
    group.push(node);
    byType.set(node.type, group);
  }
  const typeOrder = [...GRAPH_NODE_TYPES, ...[...byType.keys()].filter((t) => !GRAPH_NODE_TYPES.includes(t))];
  typeOrder.forEach((type, typeIndex) => {
    const group = byType.get(type) ?? [];
    const angle0 = (typeIndex / Math.max(typeOrder.length, 1)) * Math.PI * 2;
    group.forEach((node, i) => {
      const angle = angle0 + (i / Math.max(group.length, 1)) * (Math.PI * 2) / Math.max(typeOrder.length, 1);
      const r = radius * (0.55 + random() * 0.4);
      positions.set(node.id, {
        x: cx + Math.cos(angle) * r,
        y: cy + Math.sin(angle) * r * 0.8,
      });
    });
  });

  const area = width * height;
  const k = Math.sqrt(area / Math.max(graph.nodes.length, 1));
  const adjacency = new Map<string, string[]>();
  for (const node of graph.nodes) adjacency.set(node.id, []);
  for (const edge of graph.edges) {
    adjacency.get(edge.source)?.push(edge.target);
    adjacency.get(edge.target)?.push(edge.source);
  }

  // Fruchterman–Reingold, 140 iterations, temperature cooling to zero.
  const displacement = new Map<string, { x: number; y: number }>();
  for (let iteration = 0; iteration < 140; iteration++) {
    const temperature = ((140 - iteration) / 140) * (width / 10);
    for (const node of graph.nodes) displacement.set(node.id, { x: 0, y: 0 });

    for (let i = 0; i < graph.nodes.length; i++) {
      const nodeI = graph.nodes[i];
      if (!nodeI) continue;
      for (let j = i + 1; j < graph.nodes.length; j++) {
        const nodeJ = graph.nodes[j];
        if (!nodeJ) continue;
        const a = positions.get(nodeI.id) ?? { x: cx, y: cy };
        const b = positions.get(nodeJ.id) ?? { x: cx, y: cy };
        let dx = a.x - b.x;
        let dy = a.y - b.y;
        let dist = Math.sqrt(dx * dx + dy * dy);
        if (dist < 0.01) {
          dx = (random() - 0.5) * 0.1;
          dy = (random() - 0.5) * 0.1;
          dist = Math.sqrt(dx * dx + dy * dy);
        }
        const force = Math.min((k * k) / dist, 40);
        const fx = (dx / dist) * force;
        const fy = (dy / dist) * force;
        const da = displacement.get(nodeI.id) ?? { x: 0, y: 0 };
        const db = displacement.get(nodeJ.id) ?? { x: 0, y: 0 };
        da.x += fx;
        da.y += fy;
        db.x -= fx;
        db.y -= fy;
      }
    }
    for (const edge of graph.edges) {
      const a = positions.get(edge.source);
      const b = positions.get(edge.target);
      if (!a || !b) continue;
      const dx = a.x - b.x;
      const dy = a.y - b.y;
      const dist = Math.max(Math.sqrt(dx * dx + dy * dy), 0.01);
      const force = Math.min((dist * dist) / k, 40);
      const fx = (dx / dist) * force;
      const fy = (dy / dist) * force;
      const da = displacement.get(edge.source) ?? { x: 0, y: 0 };
      const db = displacement.get(edge.target) ?? { x: 0, y: 0 };
      da.x -= fx;
      da.y -= fy;
      db.x += fx;
      db.y += fy;
    }
    for (const node of graph.nodes) {
      const pos = positions.get(node.id) ?? { x: cx, y: cy };
      const disp = displacement.get(node.id) ?? { x: 0, y: 0 };
      const dist = Math.max(Math.sqrt(disp.x * disp.x + disp.y * disp.y), 0.01);
      const capped = Math.min(dist, temperature);
      pos.x += (disp.x / dist) * capped;
      pos.y += (disp.y / dist) * capped;
      // Gentle gravity toward the centre, then clamp inside the canvas.
      pos.x += (cx - pos.x) * 0.02;
      pos.y += (cy - pos.y) * 0.02;
      pos.x = Math.min(Math.max(pos.x, margin), width - margin);
      pos.y = Math.min(Math.max(pos.y, margin), height - margin);
    }
  }

  const nodes: LaidOutGraphNode[] = graph.nodes.map((node) => {
    const pos = positions.get(node.id) ?? { x: cx, y: cy };
    return { ...node, x: pos.x, y: pos.y };
  });
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const edges: LaidOutGraphEdge[] = [];
  for (const edge of graph.edges) {
    const a = byId.get(edge.source);
    const b = byId.get(edge.target);
    if (!a || !b) continue; // a capped-out endpoint never draws a dangling edge
    edges.push({ edge, x1: a.x, y1: a.y, x2: b.x, y2: b.y });
  }
  return { nodes, edges, width, height };
}
