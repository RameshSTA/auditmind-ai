"use client";

/**
 * Knowledge graph — the engagement's real vendor / document / transaction / finding network, drawn
 * as an interactive 3D scene on a <canvas>.
 *
 * Layout: a 3D force-directed simulation (see `lib/graph3d.ts`) computed once per payload, so
 * vendors pull their transactions into clusters and unconnected documents/findings settle around
 * them. Rendering: perspective projection with depth-shaded spheres, flowing edge particles and
 * pulsing rings on high-risk nodes. The scene turns slowly on its own (not for users who prefer
 * reduced motion, and never while you are interacting).
 *
 * Interaction: drag to rotate, wheel/pinch buttons to zoom, click a node to select it (the camera
 * flies to it, its neighbours light up, the inspector shows its lineage). A searchable node list
 * sits beside the canvas — the same selection by keyboard or screen reader. The graph never
 * invents a node: everything drawn comes from the knowledge-graph endpoint, capped at 200 nodes
 * with a plain-language notice when the cap cuts nodes off.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";

import { bffGet } from "@/lib/client-api";
import { GRAPH_NODE_TYPES } from "@/lib/graph";
import {
  NODE_COLORS,
  buildAdjacency,
  focusYawFor,
  layoutForce3d,
  nodeBaseRadius,
  project,
  type Camera,
  type Projected,
} from "@/lib/graph3d";
import type { KnowledgeGraph, NodeLineage } from "@/lib/types";
import { ErrorNotice } from "@/components/ui";

const TYPE_LABEL: Record<string, string> = {
  vendor: "Vendors",
  document: "Documents",
  transaction: "Transactions",
  finding: "Findings",
};

function truncate(label: string, max = 26): string {
  return label.length > max ? `${label.slice(0, max - 1)}…` : label;
}

export function KnowledgeGraphCanvas({
  engagementId,
  focusNodeIds = [],
  focusLabel = null,
  height = 560,
}: {
  engagementId: string;
  /** Node ids to ring in the graph — e.g. an investigation's working-set items. */
  focusNodeIds?: string[];
  /** Select (and fly to) the node with this label once the graph has loaded — e.g. a vendor name. */
  focusLabel?: string | null;
  height?: number;
}) {
  const [activeTypes, setActiveTypes] = useState<ReadonlySet<string>>(new Set(GRAPH_NODE_TYPES));
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [hoveredId, setHoveredId] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [paused, setPaused] = useState(false);

  const wrapRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const camera = useRef<Camera>({ yaw: 0.6, pitch: 0.28, zoom: 1, panX: 0, panY: 0 });
  const target = useRef<{ yaw: number; pitch: number; zoom: number } | null>(null);
  const lastInteraction = useRef(0);
  const projected = useRef<Projected[]>([]);
  const hoveredRef = useRef<string | null>(null);
  const selectedRef = useRef<string | null>(null);
  const pausedRef = useRef(false);
  const drag = useRef<{
    startX: number;
    startY: number;
    lastX: number;
    lastY: number;
    moved: boolean;
    pan: boolean;
  } | null>(null);

  const typesParam = [...activeTypes].sort().join(",");
  const graphQuery = useQuery({
    queryKey: ["kg-graph", engagementId, typesParam],
    queryFn: () =>
      bffGet<KnowledgeGraph>(
        `/api/bff/engagements/${engagementId}/knowledge-graph/graph?limit=200&types=${typesParam}`,
      ),
    enabled: activeTypes.size > 0,
  });
  const graph = graphQuery.data ?? null;
  const layout = useMemo(() => (graph ? layoutForce3d(graph) : null), [graph]);
  // The <canvas> only exists once there is something to draw, so effects that attach to it must
  // wait for this flag instead of running (and finding nothing) on first mount.
  const ready = layout !== null && layout.nodes.length > 0;
  const adjacency = useMemo(() => (graph ? buildAdjacency(graph) : new Map<string, Set<string>>()), [graph]);
  const adjacencyRef = useRef(adjacency);
  const layoutRef = useRef(layout);
  const focusRef = useRef(new Set(focusNodeIds));
  useEffect(() => {
    adjacencyRef.current = adjacency;
    layoutRef.current = layout;
  }, [adjacency, layout]);
  useEffect(() => {
    focusRef.current = new Set(focusNodeIds);
  }, [focusNodeIds]);
  useEffect(() => {
    selectedRef.current = selectedId;
  }, [selectedId]);
  useEffect(() => {
    pausedRef.current = paused;
  }, [paused]);

  // A new payload re-lays the graph out: drop the selection that belonged to the old one.
  useEffect(() => {
    setSelectedId(null);
    setHoveredId(null);
    hoveredRef.current = null;
  }, [graph]);

  const selectNode = useCallback((id: string | null) => {
    setSelectedId(id);
    if (!id) {
      target.current = null;
      return;
    }
    const node = layoutRef.current?.nodes.find((n) => n.id === id);
    if (!node) return;
    lastInteraction.current = performance.now();
    // Yaw turns the node to face us; the matching pitch lifts/lowers it onto the centre line.
    const facing = Math.hypot(node.x, node.z) || 1;
    const pitch = Math.max(-1.2, Math.min(1.2, Math.atan2(node.y, facing)));
    target.current = { yaw: focusYawFor(node, camera.current.yaw), pitch, zoom: 1.5 };
  }, []);

  // Select-by-label (the Knowledge Graph page's "View network" buttons).
  useEffect(() => {
    if (!focusLabel || !layout) return;
    const wanted = focusLabel.trim().toLowerCase();
    const match = layout.nodes.find((n) => n.label.trim().toLowerCase() === wanted);
    if (match) selectNode(match.id);
  }, [focusLabel, layout, selectNode]);

  const selectedNode = layout?.nodes.find((n) => n.id === selectedId) ?? null;
  const lineageQuery = useQuery({
    queryKey: ["kg-node-lineage", engagementId, selectedNode?.type, selectedNode?.id],
    queryFn: () =>
      bffGet<NodeLineage>(
        `/api/bff/engagements/${engagementId}/knowledge-graph/nodes/${selectedNode?.type}/${selectedNode?.id}/lineage`,
      ),
    enabled: selectedNode !== null,
  });

  function toggleType(type: string) {
    setActiveTypes((current) => {
      const next = new Set(current);
      if (next.has(type)) next.delete(type);
      else next.add(type);
      return next;
    });
  }

  // ---- render loop -------------------------------------------------------------------------
  useEffect(() => {
    const canvas = canvasRef.current;
    const wrap = wrapRef.current;
    if (!canvas || !wrap) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    const context: CanvasRenderingContext2D = ctx;
    const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    let width = wrap.clientWidth;
    let dpr = window.devicePixelRatio || 1;
    function resize() {
      width = wrap!.clientWidth;
      dpr = window.devicePixelRatio || 1;
      canvas!.width = Math.max(1, Math.floor(width * dpr));
      canvas!.height = Math.max(1, Math.floor(height * dpr));
    }
    resize();
    const observer = new ResizeObserver(resize);
    observer.observe(wrap);

    let ink = "#1f2937";
    let paper = "#ffffff";
    let frame = 0;
    let raf = 0;
    let last = performance.now();

    function readTheme() {
      const style = getComputedStyle(document.documentElement);
      const rgb = (name: string, fallback: string) => {
        const v = style.getPropertyValue(name).trim();
        return v ? `rgb(${v.replace(/\s+/g, ",")})` : fallback;
      };
      ink = rgb("--ink", ink);
      paper = rgb("--paper", paper);
    }
    readTheme();

    function draw(now: number) {
      raf = requestAnimationFrame(draw);
      const dt = Math.min(64, now - last);
      last = now;
      frame += 1;
      if (frame % 90 === 0) readTheme();
      const lay = layoutRef.current;
      const cam = camera.current;

      // Camera: ease toward a fly-to target; otherwise drift slowly when idle.
      const tgt = target.current;
      if (tgt) {
        cam.yaw += (tgt.yaw - cam.yaw) * 0.09;
        cam.pitch += (tgt.pitch - cam.pitch) * 0.09;
        cam.zoom += (tgt.zoom - cam.zoom) * 0.09;
        cam.panX *= 0.9;
        cam.panY *= 0.9;
        if (
          Math.abs(tgt.yaw - cam.yaw) < 0.002 &&
          Math.abs(tgt.zoom - cam.zoom) < 0.005 &&
          Math.abs(tgt.pitch - cam.pitch) < 0.002
        ) {
          target.current = null;
        }
      } else if (
        !reduceMotion &&
        !pausedRef.current &&
        !drag.current &&
        selectedRef.current === null &&
        now - lastInteraction.current > 2500
      ) {
        cam.yaw += dt * 0.00011;
      }

      context.setTransform(dpr, 0, 0, dpr, 0, 0);
      context.clearRect(0, 0, width, height);
      if (!lay || lay.nodes.length === 0) {
        projected.current = [];
        return;
      }

      const t = now / 1000;
      const cx = width / 2;
      const cy = height / 2;
      const fit = Math.min(width, height * 1.25) / 640;
      const points: Projected[] = lay.nodes.map((node) =>
        project(node, cam, cx, cy, fit, nodeBaseRadius(node)),
      );
      const byId = new Map(points.map((p) => [p.node.id, p]));
      const selected = selectedRef.current;
      const hovered = hoveredRef.current;
      const spotlight = selected ?? hovered;
      const near = spotlight ? adjacencyRef.current.get(spotlight) : undefined;
      const isLit = (id: string) => !spotlight || id === spotlight || (near?.has(id) ?? false);

      // Edges (back-to-front is unnecessary for thin lines; alpha carries depth).
      for (let i = 0; i < lay.edges.length; i += 1) {
        const edge = lay.edges[i]!;
        const a = byId.get(edge.source);
        const b = byId.get(edge.target);
        if (!a || !b) continue;
        const lit = !spotlight || edge.source === spotlight || edge.target === spotlight;
        const depth = (a.depth + b.depth) / 2;
        context.strokeStyle = lit
          ? spotlight
            ? "rgba(47,111,224,0.75)"
            : `rgba(120,134,160,${0.16 + depth * 0.3})`
          : "rgba(120,134,160,0.06)";
        context.lineWidth = lit && spotlight ? 1.6 : 1;
        context.beginPath();
        context.moveTo(a.sx, a.sy);
        context.lineTo(b.sx, b.sy);
        context.stroke();
        if (!reduceMotion && lit) {
          const p = (t * 0.22 + i * 0.173) % 1;
          context.fillStyle = spotlight ? "rgba(47,111,224,0.95)" : "rgba(47,111,224,0.55)";
          context.beginPath();
          context.arc(a.sx + (b.sx - a.sx) * p, a.sy + (b.sy - a.sy) * p, 1.8 * depthScale(depth), 0, 6.2832);
          context.fill();
        }
      }

      // Nodes, back to front.
      const order = [...points].sort((p, q) => p.z - q.z);
      for (const p of order) {
        const node = p.node;
        const lit = isLit(node.id);
        const color = NODE_COLORS[node.type] ?? "#64748b";
        const r = p.radius;
        context.globalAlpha = lit ? 0.72 + p.depth * 0.28 : 0.14;

        const risky = node.risk === "critical" || node.risk === "high";
        if (risky && lit) {
          const ping = reduceMotion ? 0.5 : (t * 0.9 + p.node.id.length * 0.13) % 1;
          context.strokeStyle = node.risk === "critical" ? "#ef4444" : "#f59e0b";
          context.globalAlpha = (lit ? 0.5 : 0.1) * (1 - ping);
          context.lineWidth = 2;
          context.beginPath();
          context.arc(p.sx, p.sy, r + 4 + ping * 16, 0, 6.2832);
          context.stroke();
          context.globalAlpha = lit ? 0.72 + p.depth * 0.28 : 0.14;
        }

        // Soft shadow + sphere shading (offset highlight) = the 3D look.
        const grad = context.createRadialGradient(p.sx - r * 0.35, p.sy - r * 0.4, r * 0.1, p.sx, p.sy, r);
        grad.addColorStop(0, shade(color, 0.7));
        grad.addColorStop(0.3, color);
        grad.addColorStop(1, shade(color, -0.45));
        context.fillStyle = grad;
        context.beginPath();
        context.arc(p.sx, p.sy, r, 0, 6.2832);
        context.fill();

        const isSel = node.id === selected;
        const isFocus = focusRef.current.has(node.id);
        if (isSel || isFocus || node.id === hovered) {
          context.globalAlpha = 1;
          context.strokeStyle = isSel ? ink : "#2f6fe0";
          context.lineWidth = isSel ? 2.5 : 2;
          context.setLineDash(isFocus && !isSel ? [4, 3] : []);
          context.beginPath();
          context.arc(p.sx, p.sy, r + 4, 0, 6.2832);
          context.stroke();
          context.setLineDash([]);
        }
      }
      context.globalAlpha = 1;

      // Labels: hubs and findings always, everything else when lit by hover/selection.
      context.font = "600 11px system-ui, -apple-system, 'Segoe UI', sans-serif";
      context.textAlign = "center";
      for (const p of order) {
        const node = p.node;
        const important = node.type === "vendor" || node.type === "finding";
        const lit = isLit(node.id) && (spotlight !== null || important);
        const show = spotlight ? lit && (node.id === spotlight || important || near?.has(node.id)) : important && p.depth > 0.35;
        if (!show) continue;
        const text = truncate(node.label);
        const w = context.measureText(text).width + 10;
        const y = p.sy + p.radius + 15;
        context.globalAlpha = 0.5 + p.depth * 0.5;
        context.fillStyle = paper;
        context.beginPath();
        context.roundRect(p.sx - w / 2, y - 11, w, 16, 6);
        context.fill();
        context.fillStyle = ink;
        context.fillText(text, p.sx, y);
      }
      context.globalAlpha = 1;
      projected.current = order;
    }
    raf = requestAnimationFrame(draw);
    return () => {
      cancelAnimationFrame(raf);
      observer.disconnect();
    };
  }, [height, ready]);

  // ---- pointer + wheel ---------------------------------------------------------------------
  function hit(clientX: number, clientY: number): string | null {
    const rect = canvasRef.current?.getBoundingClientRect();
    if (!rect) return null;
    const x = clientX - rect.left;
    const y = clientY - rect.top;
    const list = projected.current;
    for (let i = list.length - 1; i >= 0; i -= 1) {
      const p = list[i]!;
      const dx = p.sx - x;
      const dy = p.sy - y;
      const reach = Math.max(p.radius, 7) + 3;
      if (dx * dx + dy * dy <= reach * reach) return p.node.id;
    }
    return null;
  }

  function onPointerDown(event: React.PointerEvent<HTMLCanvasElement>) {
    if (event.button !== 0 && event.button !== 2) return;
    canvasRef.current?.setPointerCapture(event.pointerId);
    drag.current = {
      startX: event.clientX,
      startY: event.clientY,
      lastX: event.clientX,
      lastY: event.clientY,
      moved: false,
      pan: event.button === 2 || event.shiftKey,
    };
    lastInteraction.current = performance.now();
    target.current = null;
  }

  function onPointerMove(event: React.PointerEvent<HTMLCanvasElement>) {
    const d = drag.current;
    if (!d) {
      const id = hit(event.clientX, event.clientY);
      if (id !== hoveredRef.current) {
        hoveredRef.current = id;
        setHoveredId(id);
      }
      return;
    }
    const dx = event.clientX - d.lastX;
    const dy = event.clientY - d.lastY;
    d.lastX = event.clientX;
    d.lastY = event.clientY;
    if (Math.hypot(event.clientX - d.startX, event.clientY - d.startY) > 4) d.moved = true;
    if (!d.moved) return;
    const cam = camera.current;
    if (d.pan) {
      cam.panX += dx;
      cam.panY += dy;
    } else {
      cam.yaw += dx * 0.006;
      cam.pitch = Math.max(-1.25, Math.min(1.25, cam.pitch + dy * 0.006));
    }
    lastInteraction.current = performance.now();
  }

  function onPointerUp(event: React.PointerEvent<HTMLCanvasElement>) {
    const d = drag.current;
    drag.current = null;
    if (d && !d.moved) {
      const id = hit(event.clientX, event.clientY);
      selectNode(id === selectedRef.current ? null : id);
    }
    lastInteraction.current = performance.now();
  }

  // Non-passive wheel listener: zooming the graph must not scroll the page.
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const handler = (event: WheelEvent) => {
      event.preventDefault();
      const cam = camera.current;
      cam.zoom = Math.min(3.2, Math.max(0.45, cam.zoom * Math.exp(-event.deltaY * 0.0015)));
      target.current = null;
      lastInteraction.current = performance.now();
    };
    canvas.addEventListener("wheel", handler, { passive: false });
    return () => canvas.removeEventListener("wheel", handler);
  }, [ready]);

  function zoomBy(factor: number) {
    const cam = camera.current;
    cam.zoom = Math.min(3.2, Math.max(0.45, cam.zoom * factor));
    target.current = null;
    lastInteraction.current = performance.now();
  }

  function resetView() {
    camera.current = { yaw: 0.6, pitch: 0.28, zoom: 1, panX: 0, panY: 0 };
    target.current = null;
    setSelectedId(null);
    lastInteraction.current = 0;
  }

  const listNodes = useMemo(() => {
    if (!layout) return [];
    const q = query.trim().toLowerCase();
    return layout.nodes
      .filter((n) => (q ? n.label.toLowerCase().includes(q) : n.type !== "transaction"))
      .sort((a, b) => a.type.localeCompare(b.type) || a.label.localeCompare(b.label))
      .slice(0, 60);
  }, [layout, query]);

  const hovered = hoveredId ? (layout?.nodes.find((n) => n.id === hoveredId) ?? null) : null;

  return (
    <div className="panel-stack">
      <div className="kg3d-filters" role="group" aria-label="Filter graph by node type">
        {GRAPH_NODE_TYPES.map((type) => {
          const active = activeTypes.has(type);
          const count = graph?.counts[type] ?? 0;
          return (
            <button
              key={type}
              type="button"
              className={`kg3d-chip${active ? " kg3d-chip-on" : ""}`}
              aria-pressed={active}
              onClick={() => toggleType(type)}
            >
              <i style={{ background: NODE_COLORS[type] }} aria-hidden="true" />
              {TYPE_LABEL[type] ?? type} <span>{count}</span>
            </button>
          );
        })}
        <span className="muted kg3d-source">
          {graph?.source === "postgres-fallback"
            ? "Neo4j unreachable — showing the Postgres fallback graph."
            : "Live from Neo4j"}
        </span>
      </div>

      {graphQuery.isLoading ? <p className="muted">Loading knowledge graph…</p> : null}
      {graphQuery.error ? <ErrorNotice error={graphQuery.error} /> : null}
      {activeTypes.size === 0 ? (
        <p className="muted">Select at least one node type to draw the graph.</p>
      ) : null}
      {graph && graph.nodes.length === 0 ? (
        <p className="muted">
          No graph yet — resolve vendors on the Knowledge Graph tab, or upload a document, and the
          network appears here.
        </p>
      ) : null}
      {graph && graph.truncated ? (
        <p className="muted" role="status">
          Showing {graph.nodes.length} of {graph.total_nodes} nodes (200-node cap) — narrow the type
          filter to see the rest.
        </p>
      ) : null}

      {layout && layout.nodes.length > 0 ? (
        <div className="kg3d">
          <div className="kg3d-stage" ref={wrapRef} style={{ height }}>
            <canvas
              ref={canvasRef}
              role="img"
              aria-label="Interactive 3D knowledge graph of vendors, documents, transactions and findings. Use the node list to select by keyboard."
              style={{ width: "100%", height, cursor: hovered ? "pointer" : "grab", touchAction: "none" }}
              onPointerDown={onPointerDown}
              onPointerMove={onPointerMove}
              onPointerUp={onPointerUp}
              onPointerLeave={() => {
                if (hoveredRef.current) {
                  hoveredRef.current = null;
                  setHoveredId(null);
                }
              }}
              onContextMenu={(e) => e.preventDefault()}
            />
            {hovered ? (
              <div className="kg3d-tip" aria-hidden="true">
                <strong>{hovered.label}</strong>
                <span>
                  {hovered.type}
                  {hovered.risk ? ` · risk ${hovered.risk}` : ""}
                </span>
                {Object.entries(hovered.detail).map(([key, value]) => (
                  <span key={key}>
                    {key.replace(/_/g, " ")}: {value}
                  </span>
                ))}
              </div>
            ) : null}
            <div className="kg3d-controls">
              <button type="button" aria-label="Zoom in" onClick={() => zoomBy(1.25)}>
                +
              </button>
              <button type="button" aria-label="Zoom out" onClick={() => zoomBy(0.8)}>
                −
              </button>
              <button
                type="button"
                aria-label={paused ? "Resume rotation" : "Pause rotation"}
                aria-pressed={paused}
                onClick={() => setPaused((p) => !p)}
              >
                {paused ? "▶" : "❚❚"}
              </button>
              <button type="button" aria-label="Reset view" onClick={resetView}>
                ⟲
              </button>
            </div>
            <p className="kg3d-hint" aria-hidden="true">
              Drag to rotate · scroll to zoom · click a node
            </p>
          </div>

          <aside className="kg3d-list" aria-label="Graph nodes">
            <input
              type="search"
              className="field"
              placeholder="Find a node…"
              aria-label="Find a node"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
            <ul>
              {listNodes.map((node) => (
                <li key={node.id}>
                  <button
                    type="button"
                    className={node.id === selectedId ? "kg3d-item kg3d-item-on" : "kg3d-item"}
                    aria-pressed={node.id === selectedId}
                    onClick={() => selectNode(node.id === selectedId ? null : node.id)}
                  >
                    <i style={{ background: NODE_COLORS[node.type] }} aria-hidden="true" />
                    <span>{truncate(node.label, 30)}</span>
                    {node.risk === "high" || node.risk === "critical" ? <em>{node.risk}</em> : null}
                  </button>
                </li>
              ))}
              {listNodes.length === 0 ? <li className="muted">No node matches.</li> : null}
            </ul>
          </aside>
        </div>
      ) : null}

      {selectedNode ? (
        <section className="card fade-in" aria-label={`Details for ${selectedNode.label}`}>
          <div className="panel-header-row">
            <h3>
              {selectedNode.label} <span className="muted">· {selectedNode.type}</span>
            </h3>
            <button type="button" className="btn" onClick={() => selectNode(null)}>
              Close
            </button>
          </div>
          {selectedNode.risk ? <p className="muted">Risk: {selectedNode.risk}</p> : null}
          {graph?.truncated && (adjacency.get(selectedNode.id)?.size ?? 0) === 0 ? (
            <p className="muted" role="status">
              No connections are drawn for this node — they may be beyond the 200-node cap. Switch
              off Documents or Findings above to make room for more transactions.
            </p>
          ) : null}
          {Object.keys(selectedNode.detail).length > 0 ? (
            <p className="muted">
              {Object.entries(selectedNode.detail)
                .map(([k, v]) => `${k.replace(/_/g, " ")}: ${v}`)
                .join(" · ")}
            </p>
          ) : null}
          {lineageQuery.isLoading ? <p className="muted">Loading lineage…</p> : null}
          {lineageQuery.error ? <ErrorNotice error={lineageQuery.error} /> : null}
          {lineageQuery.data ? (
            <ol className="mt-2" style={{ listStyle: "none", padding: 0 }}>
              {lineageQuery.data.stages.map((stage, index) => (
                <li key={stage.key} className="mt-2">
                  <div>
                    <strong>
                      {index + 1}. {stage.label}
                    </strong>{" "}
                    <span className="muted">({stage.count})</span>
                  </div>
                  {stage.items.length > 0 ? (
                    <ul className="muted" style={{ margin: "2px 0 0 18px" }}>
                      {stage.items.slice(0, 8).map((item) => (
                        <li key={item.id}>
                          {item.label}
                          {item.severity ? ` — ${item.severity}` : ""}
                          {item.status ? ` — ${item.status}` : ""}
                        </li>
                      ))}
                      {stage.items.length > 8 ? <li>…and {stage.items.length - 8} more</li> : null}
                    </ul>
                  ) : null}
                </li>
              ))}
            </ol>
          ) : null}
        </section>
      ) : null}
    </div>
  );
}

function depthScale(depth: number): number {
  return 0.6 + depth * 0.8;
}

/** Darken (negative) or lighten (positive) a #rrggbb colour. */
function shade(hex: string, amount: number): string {
  const n = parseInt(hex.slice(1), 16);
  const adjust = (c: number) => Math.max(0, Math.min(255, Math.round(c + c * amount)));
  const r = adjust((n >> 16) & 255);
  const g = adjust((n >> 8) & 255);
  const b = adjust(n & 255);
  return `rgb(${r},${g},${b})`;
}
