import { describe, expect, it } from "vitest";

import {
  WORLD_RADIUS,
  buildAdjacency,
  focusYawFor,
  layoutForce3d,
  nodeBaseRadius,
  project,
} from "../src/lib/graph3d";
import type { KnowledgeGraph, KnowledgeGraphNode } from "../src/lib/types";

function sample(): KnowledgeGraph {
  const nodes: KnowledgeGraphNode[] = [
    { id: "v1", type: "vendor" as const, label: "Acme", risk: "high", detail: { transaction_count: "9" } },
    { id: "v2", type: "vendor" as const, label: "Meridian", risk: null, detail: { transaction_count: "3" } },
    ...Array.from({ length: 12 }, (_, i) => ({
      id: `t${i}`,
      type: "transaction" as const,
      label: `T${i}`,
      risk: null,
      detail: {},
    })),
    { id: "f1", type: "finding" as const, label: "Dup payment", risk: "critical", detail: {} },
  ];
  const edges = Array.from({ length: 12 }, (_, i) => ({
    source: `t${i}`,
    target: i < 8 ? "v1" : "v2",
    label: "paid",
    weight: 1,
  }));
  return { nodes, edges, source: "neo4j", truncated: false, total_nodes: nodes.length, counts: {} };
}

describe("layoutForce3d", () => {
  it("is deterministic and keeps every node and edge", () => {
    const a = layoutForce3d(sample());
    const b = layoutForce3d(sample());
    expect(a.nodes).toHaveLength(15);
    expect(a.edges).toHaveLength(12);
    expect(a.nodes.map((n) => [n.x, n.y, n.z])).toEqual(b.nodes.map((n) => [n.x, n.y, n.z]));
  });

  it("produces finite 3D coordinates within the world radius, using all three axes", () => {
    const { nodes } = layoutForce3d(sample());
    for (const n of nodes) {
      expect(Number.isFinite(n.x + n.y + n.z)).toBe(true);
      expect(Math.hypot(n.x, n.y, n.z)).toBeLessThan(WORLD_RADIUS * 3);
    }
    const spread = (axis: "x" | "y" | "z") => Math.max(...nodes.map((n) => n[axis])) - Math.min(...nodes.map((n) => n[axis]));
    expect(spread("x")).toBeGreaterThan(20);
    expect(spread("y")).toBeGreaterThan(20);
    expect(spread("z")).toBeGreaterThan(20);
  });

  it("pulls a vendor's transactions closer to it than to the other vendor", () => {
    const { nodes } = layoutForce3d(sample());
    const at = (id: string) => nodes.find((n) => n.id === id)!;
    const dist = (a: string, b: string) =>
      Math.hypot(at(a).x - at(b).x, at(a).y - at(b).y, at(a).z - at(b).z);
    const toOwn = [0, 1, 2, 3].reduce((sum, i) => sum + dist(`t${i}`, "v1"), 0);
    const toOther = [0, 1, 2, 3].reduce((sum, i) => sum + dist(`t${i}`, "v2"), 0);
    expect(toOwn).toBeLessThan(toOther);
  });

  it("handles an empty graph", () => {
    const empty = layoutForce3d({ nodes: [], edges: [], source: "neo4j", truncated: false, total_nodes: 0, counts: {} });
    expect(empty.nodes).toEqual([]);
  });
});

describe("project / focus / helpers", () => {
  const node = { id: "a", type: "vendor" as const, label: "A", risk: null, detail: {}, x: 100, y: 0, z: 0 };
  const cam = { yaw: 0, pitch: 0, zoom: 1, panX: 0, panY: 0 };

  it("projects the origin to the canvas centre and nearer nodes appear larger", () => {
    const origin = project({ ...node, x: 0 }, cam, 300, 200, 1, 10);
    expect(origin.sx).toBeCloseTo(300);
    expect(origin.sy).toBeCloseTo(200);
    const near = project({ ...node, x: 0, z: 150 }, cam, 300, 200, 1, 10);
    const far = project({ ...node, x: 0, z: -150 }, cam, 300, 200, 1, 10);
    expect(near.radius).toBeGreaterThan(far.radius);
    expect(near.z).toBeGreaterThan(far.z);
    expect(near.depth).toBeGreaterThan(far.depth);
  });

  it("focusYawFor turns a node to face the viewer (screen x ≈ 0, nearest)", () => {
    const yaw = focusYawFor({ x: 100, z: 0 }, 0);
    const p = project(node, { ...cam, yaw }, 0, 0, 1, 10);
    expect(Math.abs(p.sx)).toBeLessThan(1);
    expect(p.z).toBeGreaterThan(90);
  });

  it("builds a symmetric adjacency map and sizes vendors by activity", () => {
    const adj = buildAdjacency(sample());
    expect(adj.get("v1")?.has("t0")).toBe(true);
    expect(adj.get("t0")?.has("v1")).toBe(true);
    const big = nodeBaseRadius({ ...node, detail: { transaction_count: "60" } });
    const small = nodeBaseRadius({ ...node, detail: { transaction_count: "1" } });
    expect(big).toBeGreaterThan(small);
  });
});
