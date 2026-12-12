/**
 * 3D force-directed layout + perspective projection for the knowledge graph canvas.
 *
 * Pure functions, no DOM: the layout is deterministic (seeded from the node ids, so the same
 * payload always settles to the same shape) and is unit-tested. Nothing here invents data — it
 * only decides where each real node and edge is drawn.
 */
import type { KnowledgeGraph, KnowledgeGraphEdge, KnowledgeGraphNode } from "@/lib/types";

export const NODE_COLORS: Record<string, string> = {
  vendor: "#2f6fe0",
  document: "#8b5cf6",
  transaction: "#f59e0b",
  finding: "#ef4444",
};

export interface Node3d extends KnowledgeGraphNode {
  x: number;
  y: number;
  z: number;
}

export interface Layout3d {
  nodes: Node3d[];
  edges: KnowledgeGraphEdge[];
}

export interface Camera {
  yaw: number;
  pitch: number;
  zoom: number;
  panX: number;
  panY: number;
}

export interface Projected {
  node: Node3d;
  sx: number;
  sy: number;
  /** Camera-space depth, larger = nearer. Used for back-to-front ordering. */
  z: number;
  /** 0 (far) … 1 (near): drives alpha so distance reads as haze. */
  depth: number;
  radius: number;
}

/** World radius the settled layout is normalised to. */
export const WORLD_RADIUS = 230;
const FOCAL = 900;

function hash(text: string): number {
  let h = 2166136261;
  for (let i = 0; i < text.length; i += 1) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return h >>> 0;
}

function rng(seed: number): () => number {
  let state = seed;
  return () => {
    state |= 0;
    state = (state + 0x6d2b79f5) | 0;
    let t = Math.imul(state ^ (state >>> 15), 1 | state);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/** Node radius in world pixels: vendors scale with how much they transact; leaves stay small. */
export function nodeBaseRadius(node: KnowledgeGraphNode): number {
  if (node.type === "vendor") {
    const count = Number(node.detail?.transaction_count ?? 0);
    return 11 + Math.min(9, Math.sqrt(Math.max(0, count)) * 1.1);
  }
  if (node.type === "finding") return 10;
  if (node.type === "document") return 8;
  return 4.5;
}

export function buildAdjacency(graph: KnowledgeGraph): Map<string, Set<string>> {
  const map = new Map<string, Set<string>>();
  for (const edge of graph.edges) {
    if (!map.has(edge.source)) map.set(edge.source, new Set());
    if (!map.has(edge.target)) map.set(edge.target, new Set());
    map.get(edge.source)!.add(edge.target);
    map.get(edge.target)!.add(edge.source);
  }
  return map;
}

/**
 * Settles the graph with a classic force simulation in 3D: every pair repels, edges act as
 * springs, and a weak pull toward the centre keeps unconnected nodes (documents, findings) in
 * orbit rather than flung away. ~260 iterations of ≤200 nodes is a few milliseconds.
 */
export function layoutForce3d(graph: KnowledgeGraph, iterations = 260): Layout3d {
  const ids = graph.nodes.map((n) => n.id);
  const index = new Map(ids.map((id, i) => [id, i]));
  const n = ids.length;
  const random = rng(hash(ids.join("|")));
  const px = new Float64Array(n);
  const py = new Float64Array(n);
  const pz = new Float64Array(n);
  const vx = new Float64Array(n);
  const vy = new Float64Array(n);
  const vz = new Float64Array(n);

  // Start on a sphere shell so the first frames already have 3D structure.
  for (let i = 0; i < n; i += 1) {
    const u = random() * 2 - 1;
    const theta = random() * Math.PI * 2;
    const s = Math.sqrt(1 - u * u);
    const r = 120 + random() * 80;
    px[i] = r * s * Math.cos(theta);
    py[i] = r * u;
    pz[i] = r * s * Math.sin(theta);
  }

  const links = graph.edges
    .map((e) => [index.get(e.source), index.get(e.target)] as const)
    .filter((pair): pair is readonly [number, number] => pair[0] !== undefined && pair[1] !== undefined);

  for (let step = 0; step < iterations; step += 1) {
    const alpha = 1 - step / iterations;
    const cool = 0.04 + alpha * 0.96;

    for (let i = 0; i < n; i += 1) {
      for (let j = i + 1; j < n; j += 1) {
        let dx = px[i]! - px[j]!;
        let dy = py[i]! - py[j]!;
        let dz = pz[i]! - pz[j]!;
        const d2 = dx * dx + dy * dy + dz * dz + 0.5;
        const force = (5200 * cool) / d2;
        const d = Math.sqrt(d2);
        dx /= d;
        dy /= d;
        dz /= d;
        vx[i]! += dx * force;
        vy[i]! += dy * force;
        vz[i]! += dz * force;
        vx[j]! -= dx * force;
        vy[j]! -= dy * force;
        vz[j]! -= dz * force;
      }
    }
    for (const [a, b] of links) {
      const dx = px[b]! - px[a]!;
      const dy = py[b]! - py[a]!;
      const dz = pz[b]! - pz[a]!;
      const d = Math.sqrt(dx * dx + dy * dy + dz * dz) + 0.01;
      const pull = (d - 34) * 0.045;
      const fx = (dx / d) * pull;
      const fy = (dy / d) * pull;
      const fz = (dz / d) * pull;
      vx[a]! += fx;
      vy[a]! += fy;
      vz[a]! += fz;
      vx[b]! -= fx;
      vy[b]! -= fy;
      vz[b]! -= fz;
    }
    for (let i = 0; i < n; i += 1) {
      vx[i]! -= px[i]! * 0.012;
      vy[i]! -= py[i]! * 0.012;
      vz[i]! -= pz[i]! * 0.012;
      vx[i]! *= 0.82;
      vy[i]! *= 0.82;
      vz[i]! *= 0.82;
      px[i]! += vx[i]!;
      py[i]! += vy[i]!;
      pz[i]! += vz[i]!;
    }
  }

  // Normalise: centre on the centroid and scale so the 95th-percentile radius is WORLD_RADIUS.
  let cx = 0;
  let cy = 0;
  let cz = 0;
  for (let i = 0; i < n; i += 1) {
    cx += px[i]!;
    cy += py[i]!;
    cz += pz[i]!;
  }
  if (n > 0) {
    cx /= n;
    cy /= n;
    cz /= n;
  }
  const radii: number[] = [];
  for (let i = 0; i < n; i += 1) {
    px[i]! -= cx;
    py[i]! -= cy;
    pz[i]! -= cz;
    radii.push(Math.sqrt(px[i]! ** 2 + py[i]! ** 2 + pz[i]! ** 2));
  }
  radii.sort((a, b) => a - b);
  const p95 = radii[Math.floor(radii.length * 0.95)] ?? 1;
  const scale = p95 > 0 ? WORLD_RADIUS / p95 : 1;

  return {
    nodes: graph.nodes.map((node, i) => ({
      ...node,
      x: px[i]! * scale,
      y: py[i]! * scale,
      z: pz[i]! * scale,
    })),
    edges: graph.edges,
  };
}

/** Perspective projection of one node for the given camera and canvas centre. */
export function project(
  node: Node3d,
  camera: Camera,
  cx: number,
  cy: number,
  fit: number,
  baseRadius: number,
): Projected {
  const cosY = Math.cos(camera.yaw);
  const sinY = Math.sin(camera.yaw);
  const x1 = node.x * cosY + node.z * sinY;
  const z1 = -node.x * sinY + node.z * cosY;
  const cosP = Math.cos(camera.pitch);
  const sinP = Math.sin(camera.pitch);
  const y2 = node.y * cosP - z1 * sinP;
  const z2 = node.y * sinP + z1 * cosP;
  const s = FOCAL / (FOCAL - z2);
  const k = camera.zoom * fit * s;
  return {
    node,
    sx: cx + camera.panX + x1 * k,
    sy: cy + camera.panY + y2 * k,
    z: z2,
    depth: Math.max(0, Math.min(1, (z2 + WORLD_RADIUS) / (2 * WORLD_RADIUS))),
    radius: baseRadius * camera.zoom * fit * s,
  };
}

/** The yaw that turns `node` to face the viewer, taking the shortest way round from `current`. */
export function focusYawFor(node: { x: number; z: number }, current: number): number {
  const wanted = -Math.atan2(node.x, node.z);
  let delta = (wanted - current) % (Math.PI * 2);
  if (delta > Math.PI) delta -= Math.PI * 2;
  if (delta < -Math.PI) delta += Math.PI * 2;
  return current + delta;
}
