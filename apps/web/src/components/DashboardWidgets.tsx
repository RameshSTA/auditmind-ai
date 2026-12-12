"use client";

/**
 * Renders a dashboard's widgets from computed data. Used by the authenticated Dashboards panel and
 * by the public share page — the same rendering, because a shared dashboard shows exactly what the
 * owner sees, minus every action.
 *
 * Visual language: a KPI strip on top, then one card per widget with an animated chart (area line,
 * heat grid, ranked bars). Motion draws data in once and respects prefers-reduced-motion (see the
 * `dash-*` rules in globals.css). Every widget degrades honestly: an empty chart says what fills it
 * rather than drawing an empty frame or inventing points.
 */
import React from "react";

import { StatCounter } from "@/components/Reveal";
import { SeverityChip } from "@/components/ui";
import type { DashboardData, DashboardWidget, FindingSeverity } from "@/lib/types";

const SEVERITIES = ["low", "medium", "high", "critical"] as const;

const SEVERITY_VAR: Record<string, string> = {
  low: "--risk-low",
  medium: "--risk-medium",
  high: "--risk-high",
  critical: "--risk-critical",
};

const asSeverity = (value: string): FindingSeverity =>
  (["low", "medium", "high", "critical"].includes(value) ? value : "low") as FindingSeverity;

function sum(values: number[]): number {
  return values.reduce((total, value) => total + value, 0);
}

export function DashboardWidgets({
  widgets,
  data,
}: {
  widgets: DashboardWidget[];
  data: DashboardData;
}) {
  const trends = data.trends ?? [];
  const heat = data.heatmap ?? [];
  const risks = trends.map((t) => t.mean_risk_score).filter((v): v is number => v !== null);
  const kpis = [
    { label: "Transactions tested", value: sum(trends.map((t) => t.transaction_count)) },
    { label: "Anomalies flagged", value: sum(heat.map((c) => c.count)) },
    {
      label: "High / critical",
      value: sum(
        heat.filter((c) => c.severity === "high" || c.severity === "critical").map((c) => c.count),
      ),
    },
    { label: "Findings", value: (data.top_findings ?? []).length },
  ];
  const meanRisk = risks.length ? sum(risks) / risks.length : null;

  return (
    <div className="dash">
      <div className="dash-kpis">
        {kpis.map((k, i) => (
          <div key={k.label} className="dash-kpi" style={{ "--i": i } as React.CSSProperties}>
            <div className="dash-kpi-value">
              <StatCounter value={k.value} fractionDigits={0} label={k.label} />
            </div>
            <div className="dash-kpi-label">{k.label}</div>
          </div>
        ))}
        {meanRisk !== null ? (
          <div className="dash-kpi" style={{ "--i": 4 } as React.CSSProperties}>
            <div className="dash-kpi-value">
              <StatCounter value={meanRisk} fractionDigits={1} label="Mean risk score" />
            </div>
            <div className="dash-kpi-label">Mean risk score</div>
          </div>
        ) : null}
      </div>

      <div className="dash-grid">
        {widgets.map((widget) => (
          <section
            key={widget.type}
            aria-label={widget.title}
            className={`dash-card${widget.type === "trends" || widget.type === "heatmap" ? " dash-wide" : ""}`}
          >
            <h3>{widget.title}</h3>
            {widget.type === "heatmap" && <HeatmapWidget data={data} />}
            {widget.type === "vendor_network" && <VendorNetworkWidget data={data} />}
            {widget.type === "trends" && <TrendsWidget data={data} />}
            {widget.type === "top_findings" && <TopFindingsWidget data={data} />}
          </section>
        ))}
      </div>
    </div>
  );
}

function HeatmapWidget({ data }: { data: DashboardData }) {
  const cells = data.heatmap ?? [];
  if (cells.length === 0) {
    return <p className="muted">No anomalies yet — the heatmap fills in once the anomaly scan has run.</p>;
  }
  const types = [...new Set(cells.map((c) => c.anomaly_type))].sort();
  const max = Math.max(...cells.map((c) => c.count));
  const countFor = (type: string, severity: string) =>
    cells.find((c) => c.anomaly_type === type && c.severity === severity)?.count ?? 0;
  return (
    <div className="dash-heat" role="table" aria-label="Anomalies by type and severity">
      <div className="dash-heat-row dash-heat-head" role="row">
        <span role="columnheader">Anomaly type</span>
        {SEVERITIES.map((s) => (
          <span key={s} role="columnheader">
            {s}
          </span>
        ))}
      </div>
      {types.map((type, row) => (
        <div key={type} className="dash-heat-row" role="row">
          <span role="rowheader" className="dash-heat-type">
            {type.replace(/_/g, " ")}
          </span>
          {SEVERITIES.map((severity, col) => {
            const count = countFor(type, severity);
            const strength = count > 0 ? Math.round((count / max) * 70 + 18) : 0;
            return (
              <span
                key={severity}
                role="cell"
                className="dash-heat-cell"
                style={
                  {
                    "--d": `${(row * 4 + col) * 45}ms`,
                    background:
                      count > 0
                        ? `color-mix(in srgb, rgb(var(${SEVERITY_VAR[severity]})) ${strength}%, transparent)`
                        : undefined,
                  } as React.CSSProperties
                }
              >
                {count > 0 ? count : ""}
              </span>
            );
          })}
        </div>
      ))}
    </div>
  );
}

function VendorNetworkWidget({ data }: { data: DashboardData }) {
  const nodes = [...(data.vendor_network_nodes ?? [])].sort(
    (a, b) => b.transaction_count - a.transaction_count,
  );
  const edges = data.vendor_network_edges ?? [];
  if (nodes.length === 0) {
    return <p className="muted">No vendors yet — the network fills in once transactions are imported.</p>;
  }
  const shown = nodes.slice(0, 8);
  const max = Math.max(...shown.map((n) => n.transaction_count), 1);
  return (
    <div>
      <ul className="dash-bars" aria-label="Vendors by transaction count">
        {shown.map((node, i) => (
          <li key={node.name} style={{ "--i": i } as React.CSSProperties}>
            <span className="dash-bar-label" title={node.name}>
              {node.name}
            </span>
            <span className="dash-bar-track">
              <i style={{ width: `${(node.transaction_count / max) * 100}%` }} />
            </span>
            <span className="dash-bar-num">{node.transaction_count}</span>
            {node.anomaly_count > 0 ? (
              <span className="dash-badge" title="Flagged anomalies">
                {node.anomaly_count} flagged
              </span>
            ) : null}
          </li>
        ))}
      </ul>
      {nodes.length > shown.length ? (
        <p className="muted mt-2 text-xs">+ {nodes.length - shown.length} more vendors</p>
      ) : null}
      {edges.length > 0 ? (
        <div className="dash-links">
          <h4>Same-entity links</h4>
          {edges.map((edge) => (
            <span key={`${edge.source}|${edge.target}`} className="dash-chip">
              {edge.source} ↔ {edge.target}
            </span>
          ))}
        </div>
      ) : (
        <p className="muted mt-3 text-xs">
          No vendors resolved to the same entity yet — links appear once resolution merges two names.
        </p>
      )}
    </div>
  );
}

function TrendsWidget({ data }: { data: DashboardData }) {
  const points = data.trends ?? [];
  if (points.length === 0) {
    return <p className="muted">No monthly data yet.</p>;
  }
  const W = 640;
  const H = 180;
  const padX = 8;
  const padTop = 12;
  const padBottom = 8;
  const maxTx = Math.max(...points.flatMap((p) => [p.transaction_count, p.anomaly_count]), 1);
  const x = (i: number) => padX + (points.length === 1 ? (W - 2 * padX) / 2 : (i * (W - 2 * padX)) / (points.length - 1));
  const y = (v: number) => padTop + (1 - v / maxTx) * (H - padTop - padBottom);
  const line = points.map((p, i) => `${i === 0 ? "M" : "L"}${x(i)},${y(p.transaction_count)}`).join(" ");
  const area = `${line} L${x(points.length - 1)},${H - padBottom} L${x(0)},${H - padBottom} Z`;
  const anomalyLine = points.map((p, i) => `${i === 0 ? "M" : "L"}${x(i)},${y(p.anomaly_count)}`).join(" ");
  return (
    <div>
      <div className="dash-legend">
        <span>
          <i className="dash-dot dash-dot-brand" /> Transactions
        </span>
        <span>
          <i className="dash-dot dash-dot-risk" /> Anomalies
        </span>
      </div>
      <svg
        className="dash-chart"
        role="img"
        aria-label="Monthly transactions and anomalies"
        viewBox={`0 0 ${W} ${H}`}
        preserveAspectRatio="none"
      >
        <defs>
          <linearGradient id="dash-area" x1="0" x2="0" y1="0" y2="1">
            <stop offset="0%" stopColor="rgb(var(--brand))" stopOpacity="0.35" />
            <stop offset="100%" stopColor="rgb(var(--brand))" stopOpacity="0" />
          </linearGradient>
        </defs>
        {[0.25, 0.5, 0.75].map((f) => (
          <line
            key={f}
            x1={0}
            x2={W}
            y1={padTop + f * (H - padTop - padBottom)}
            y2={padTop + f * (H - padTop - padBottom)}
            className="dash-grid-line"
          />
        ))}
        <path d={area} fill="url(#dash-area)" className="dash-area" />
        <path d={line} className="dash-line" pathLength={1} />
        <path d={anomalyLine} className="dash-line dash-line-risk" pathLength={1} />
        {points.map((p, i) => (
          <circle key={p.month} cx={x(i)} cy={y(p.transaction_count)} r={4} className="dash-point">
            <title>{`${p.month}: ${p.transaction_count} transactions, ${p.anomaly_count} anomalies`}</title>
          </circle>
        ))}
      </svg>
      <div className="dash-axis">
        {points.map((p) => (
          <span key={p.month}>{p.month}</span>
        ))}
      </div>
    </div>
  );
}

function TopFindingsWidget({ data }: { data: DashboardData }) {
  const findings = data.top_findings ?? [];
  if (findings.length === 0) {
    return <p className="muted">No findings yet.</p>;
  }
  return (
    <ul className="dash-findings">
      {findings.map((finding, i) => (
        <li key={finding.id} style={{ "--i": i } as React.CSSProperties}>
          <SeverityChip severity={asSeverity(finding.severity)} />
          <span className="dash-finding-title">{finding.title}</span>
          <span className="dash-status">{finding.status}</span>
        </li>
      ))}
    </ul>
  );
}
