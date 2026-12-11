"use client";

/**
 * Animated knowledge graph — the engagement's real vendor/document/transaction/
 * finding graph, drawn as a live SVG network.
 *
 * Animation: risk nodes (critical/high) pulse red; every edge carries a flowing
 * dot travelling source → target; nodes can be dragged, the canvas panned and
 * zoomed. Hover shows a tooltip; click selects a node and the inspector below
 * shows its details plus its lineage chain (document → chunk → embedding →
 * finding → report, or the equivalent real chain for the other types).
 *
 * The layout itself is deterministic (see lib/graph.ts) — the animation is
 * presentation only; the graph never invents a node. Pan/zoom/drag are local
 * view state; the data comes from the knowledge-graph endpoint, capped at 200
 * nodes, with a plain-language notice when the cap cuts nodes off.
 */
import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";

import { bffGet } from "@/lib/client-api";
import { GRAPH_NODE_TYPES, graphNodeFill, graphNodeRadius, layoutKnowledgeGraph } from "@/lib/graph";
import type { KnowledgeGraph, NodeLineage } from "@/lib/types";
import { ErrorNotice } from "@/components/ui";

const WIDTH = 900;
const HEIGHT = 520;

function truncate(label: string, max = 22): string {
  return label.length > max ? `${label.slice(0, max - 1)}…` : label;
}

export function KnowledgeGraphCanvas({
  engagementId,
  focusNodeIds = [],
  height = HEIGHT,
}: {
  engagementId: string;
  /** Node ids to ring in the graph — e.g. an investigation's working-set items. */
  focusNodeIds?: string[];
  height?: number;
}) {
  const [activeTypes, setActiveTypes] = useState<ReadonlySet<string>>(
    new Set(GRAPH_NODE_TYPES),
  );
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [hovered, setHovered] = useState<{
    id: string;
    clientX: number;
    clientY: number;
  } | null>(null);
  const [view, setView] = useState({ x: 0, y: 0, k: 1 });
  const [offsets, setOffsets] = useState<Record<string, { x: number; y: number }>>({});
  const svgRef = useRef<SVGSVGElement | null>(null);
  const dragRef = useRef<
    | { mode: "pan"; startX: number; startY: number; viewX: number; viewY: number }
    | { mode: "node"; id: string; startX: number; startY: number; offsetX: number; offsetY: number }
    | null
  >(null);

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
  const layout = useMemo(
    () => (graph ? layoutKnowledgeGraph(graph, WIDTH, height) : null),
    [graph, height],
  );

  // Drag offsets belong to one graph payload — a refetch re-lays the graph out.
  useEffect(() => {
    setOffsets({});
    setSelectedId(null);
  }, [graph]);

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

  function svgUnitsPerPixel(): number {
    const rect = svgRef.current?.getBoundingClientRect();
    return rect ? WIDTH / rect.width : 1;
  }

  function onPointerDown(event: React.PointerEvent<SVGSVGElement>) {
    if (event.button !== 0) return;
    svgRef.current?.setPointerCapture(event.pointerId);
    dragRef.current = {
      mode: "pan",
      startX: event.clientX,
      startY: event.clientY,
      viewX: view.x,
      viewY: view.y,
    };
  }

  function onNodePointerDown(
    event: React.PointerEvent<SVGGElement>,
    nodeId: string,
  ) {
    if (event.button !== 0) return;
    event.stopPropagation();
    svgRef.current?.setPointerCapture(event.pointerId);
    const offset = offsets[nodeId] ?? { x: 0, y: 0 };
    dragRef.current = {
      mode: "node",
      id: nodeId,
      startX: event.clientX,
      startY: event.clientY,
      offsetX: offset.x,
      offsetY: offset.y,
    };
  }

  function onPointerMove(event: React.PointerEvent<SVGSVGElement>) {
    const drag = dragRef.current;
    if (!drag) return;
    const scale = svgUnitsPerPixel();
    if (drag.mode === "pan") {
      setView((v) => ({
        ...v,
        x: drag.viewX + (event.clientX - drag.startX) * scale,
        y: drag.viewY + (event.clientY - drag.startY) * scale,
      }));
    } else {
      const dx = ((event.clientX - drag.startX) * scale) / view.k;
      const dy = ((event.clientY - drag.startY) * scale) / view.k;
      setOffsets((current) => ({
        ...current,
        [drag.id]: { x: drag.offsetX + dx, y: drag.offsetY + dy },
      }));
    }
  }

  function onPointerUp() {
    dragRef.current = null;
  }

  // Non-passive wheel listener: zooming the graph must not scroll the page.
  useEffect(() => {
    const svg = svgRef.current;
    if (!svg) return;
    const handler = (event: WheelEvent) => {
      event.preventDefault();
      const rect = svg.getBoundingClientRect();
      const scale = WIDTH / rect.width;
      const cursorX = (event.clientX - rect.left) * scale;
      const cursorY = (event.clientY - rect.top) * scale;
      const factor = Math.exp(-event.deltaY * 0.0012);
      setView((v) => {
        const k = Math.min(3, Math.max(0.4, v.k * factor));
        const ratio = k / v.k;
        return {
          k,
          x: cursorX - (cursorX - v.x) * ratio,
          y: cursorY - (cursorY - v.y) * ratio,
        };
      });
    };
    svg.addEventListener("wheel", handler, { passive: false });
    return () => svg.removeEventListener("wheel", handler);
  }, []);

  function resetView() {
    setView({ x: 0, y: 0, k: 1 });
    setOffsets({});
  }

  const focus = new Set(focusNodeIds);

  return (
    <div className="panel-stack">
      <div className="flex flex-wrap gap-2" role="group" aria-label="Filter graph by node type">
        {GRAPH_NODE_TYPES.map((type) => {
          const active = activeTypes.has(type);
          const count = graph?.counts[type] ?? 0;
          return (
            <button
              key={type}
              type="button"
              className={active ? "btn btn-primary" : "btn"}
              aria-pressed={active}
              onClick={() => toggleType(type)}
            >
              {type} ({count})
            </button>
          );
        })}
        <span className="muted" style={{ alignSelf: "center" }}>
          {graph?.source === "postgres-fallback"
            ? "Neo4j unreachable — showing the Postgres fallback graph."
            : "Live from Neo4j."}
        </span>
      </div>

      {graphQuery.isLoading ? (
        <p className="muted">Loading knowledge graph…</p>
      ) : null}
      {graphQuery.error ? (
        <ErrorNotice error={graphQuery.error} />
      ) : null}
      {activeTypes.size === 0 ? (
        <p className="muted">Select at least one node type to draw the graph.</p>
      ) : null}
      {graph && graph.nodes.length === 0 ? (
        <p className="muted">
          No graph yet — resolve vendors on the Knowledge Graph tab, or upload a document, and
          the network appears here.
        </p>
      ) : null}
      {graph && graph.truncated ? (
        <p className="muted" role="status">
          Showing {graph.nodes.length} of {graph.total_nodes} nodes (200-node cap) — narrow the
          type filter to see the rest.
        </p>
      ) : null}

      {layout && layout.nodes.length > 0 ? (
        <div style={{ position: "relative" }}>
          <svg
            ref={svgRef}
            role="img"
            aria-label="Animated knowledge graph: vendors, documents, transactions and findings"
            width="100%"
            height={height}
            viewBox={`0 0 ${WIDTH} ${height}`}
            onPointerDown={onPointerDown}
            onPointerMove={onPointerMove}
            onPointerUp={onPointerUp}
            style={{ touchAction: "none", cursor: "grab", background: "rgb(var(--surface))" }}
          >
            <g transform={`translate(${view.x} ${view.y}) scale(${view.k})`}>
              {layout.edges.map((laid, index) => (
                <g key={`${laid.edge.source}->${laid.edge.target}`}>
                  <line
                    x1={laid.x1}
                    y1={laid.y1}
                    x2={laid.x2}
                    y2={laid.y2}
                    className="graph-edge"
                  />
                  <circle r={2.5} className="graph-flow-dot">
                    <animateMotion
                      dur={`${2.5 + (index % 3)}s`}
                      repeatCount="indefinite"
                      path={`M ${laid.x1} ${laid.y1} L ${laid.x2} ${laid.y2}`}
                    />
                  </circle>
                </g>
              ))}
              {layout.nodes.map((node) => {
                const offset = offsets[node.id] ?? { x: 0, y: 0 };
                const x = node.x + offset.x;
                const y = node.y + offset.y;
                const radius = graphNodeRadius(node);
                const fill = graphNodeFill(node);
                const pulsing = node.risk === "critical" || node.risk === "high";
                const selected = node.id === selectedId;
                const focused = focus.has(node.id);
                return (
                  <g
                    key={node.id}
                    transform={`translate(${x} ${y})`}
                    className="graph-node"
                    onPointerDown={(e) => onNodePointerDown(e, node.id)}
                    onClick={() => setSelectedId(node.id)}
                    onMouseEnter={(e) =>
                      setHovered({ id: node.id, clientX: e.clientX, clientY: e.clientY })
                    }
                    onMouseMove={(e) =>
                      setHovered({ id: node.id, clientX: e.clientX, clientY: e.clientY })
                    }
                    onMouseLeave={() => setHovered(null)}
                  >
                    {pulsing ? (
                      <circle r={radius + 7} className="graph-pulse" style={{ stroke: fill }} />
                    ) : null}
                    <circle
                      r={radius}
                      style={{ fill, stroke: "rgb(var(--paper))", strokeWidth: 2 }}
                    />
                    {selected || focused ? (
                      <circle
                        r={radius + 4}
                        style={{
                          fill: "none",
                          stroke: "rgb(var(--brand))",
                          strokeWidth: 2,
                          strokeDasharray: focused && !selected ? "4 3" : undefined,
                        }}
                      />
                    ) : null}
                    <text
                      y={radius + 16}
                      textAnchor="middle"
                      fontSize={11}
                      style={{ fill: "rgb(var(--ink))", pointerEvents: "none" }}
                    >
                      {truncate(node.label)}
                    </text>
                  </g>
                );
              })}
            </g>
          </svg>

          {hovered
            ? (() => {
                const node = layout.nodes.find((n) => n.id === hovered.id);
                if (!node) return null;
                return (
                  <div
                    className="graph-tooltip"
                    style={{ left: hovered.clientX + 12, top: hovered.clientY + 12, position: "fixed" }}
                  >
                    <strong>{node.label}</strong>
                    <div className="muted">
                      {node.type}
                      {node.risk ? ` · risk: ${node.risk}` : ""}
                    </div>
                    {Object.entries(node.detail).map(([key, value]) => (
                      <div key={key} className="muted">
                        {key}: {value}
                      </div>
                    ))}
                  </div>
                );
              })()
            : null}

          <div className="flex gap-2 mt-2">
            <button type="button" className="btn" onClick={() => setView((v) => ({ ...v, k: Math.min(3, v.k * 1.25) }))}>
              Zoom in
            </button>
            <button type="button" className="btn" onClick={() => setView((v) => ({ ...v, k: Math.max(0.4, v.k / 1.25) }))}>
              Zoom out
            </button>
            <button type="button" className="btn" onClick={resetView}>
              Reset view
            </button>
          </div>
        </div>
      ) : null}

      {selectedNode ? (
        <section className="card fade-in" aria-label={`Details for ${selectedNode.label}`}>
          <div className="panel-header-row">
            <h3>
              {selectedNode.label} <span className="muted">· {selectedNode.type}</span>
            </h3>
            <button type="button" className="btn" onClick={() => setSelectedId(null)}>
              Close
            </button>
          </div>
          {selectedNode.risk ? (
            <p className="muted">Risk: {selectedNode.risk}</p>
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
                      {stage.items.length > 8 ? (
                        <li>…and {stage.items.length - 8} more</li>
                      ) : null}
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
