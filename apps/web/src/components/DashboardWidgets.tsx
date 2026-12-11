"use client";

/**
 * Renders a dashboard's widgets from computed data (Phase 4). Used by the
 * authenticated Dashboards panel and by the public share page — the same
 * rendering, because a shared dashboard shows exactly what the owner sees,
 * minus every action.
 *
 * Every widget degrades honestly: an empty heatmap says "no anomalies yet"
 * rather than drawing an empty grid, and a vendor network with no resolved
 * vendors says so instead of inventing edges.
 */
import React from "react";
import { linePoints } from "@/lib/charts";
import type { DashboardData, DashboardWidget } from "@/lib/types";

const SEVERITIES = ["low", "medium", "high", "critical"] as const;

export function DashboardWidgets({
  widgets,
  data,
}: {
  widgets: DashboardWidget[];
  data: DashboardData;
}) {
  return (
    <div className="panel-stack">
      {widgets.map((widget) => (
        <section key={widget.type} aria-label={widget.title}>
          <h3>{widget.title}</h3>
          {widget.type === "heatmap" && <HeatmapWidget data={data} />}
          {widget.type === "vendor_network" && <VendorNetworkWidget data={data} />}
          {widget.type === "trends" && <TrendsWidget data={data} />}
          {widget.type === "top_findings" && <TopFindingsWidget data={data} />}
        </section>
      ))}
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
    <table className="data">
      <thead>
        <tr>
          <th>Anomaly type</th>
          {SEVERITIES.map((s) => (
            <th key={s}>{s}</th>
          ))}
        </tr>
      </thead>
      <tbody>
        {types.map((type) => (
          <tr key={type}>
            <td>{type}</td>
            {SEVERITIES.map((severity) => {
              const count = countFor(type, severity);
              return (
                <td
                  key={severity}
                  style={{
                    background:
                      count > 0
                        ? `color-mix(in srgb, rgb(var(--risk-high)) ${Math.round((count / max) * 55 + 10)}%, transparent)`
                        : undefined,
                  }}
                >
                  {count}
                </td>
              );
            })}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function VendorNetworkWidget({ data }: { data: DashboardData }) {
  const nodes = data.vendor_network_nodes ?? [];
  const edges = data.vendor_network_edges ?? [];
  if (nodes.length === 0) {
    return (
      <p className="muted">
        No vendors yet — the network fills in once transactions are imported.
      </p>
    );
  }
  return (
    <div className="panel-stack">
      <table className="data">
        <thead>
          <tr>
            <th>Vendor</th>
            <th>Transactions</th>
            <th>Anomalies</th>
          </tr>
        </thead>
        <tbody>
          {nodes.map((node) => (
            <tr key={node.name}>
              <td>{node.name}</td>
              <td>{node.transaction_count}</td>
              <td>{node.anomaly_count}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {edges.length > 0 ? (
        <div>
          <h4>Same-entity links (from vendor resolution)</h4>
          <ul>
            {edges.map((edge) => (
              <li key={`${edge.source}|${edge.target}`}>
                {edge.source} ↔ {edge.target}
              </li>
            ))}
          </ul>
        </div>
      ) : (
        <p className="muted">
          No vendors resolved to the same entity yet — links appear once vendor
          resolution merges two names.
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
  const counts = linePoints(
    points.map((p) => p.transaction_count),
    560,
    80,
  );
  const polyline = counts.map((p) => `${p.x},${p.y}`).join(" ");
  return (
    <div className="panel-stack">
      <svg
        role="img"
        aria-label="Monthly transaction counts"
        width="100%"
        height="90"
        viewBox="0 0 560 90"
        preserveAspectRatio="none"
      >
        <polyline
          points={polyline}
          fill="none"
          stroke="rgb(var(--brand))"
          strokeWidth="2"
        />
      </svg>
      <table className="data">
        <thead>
          <tr>
            <th>Month</th>
            <th>Transactions</th>
            <th>Anomalies</th>
            <th>Mean risk score</th>
          </tr>
        </thead>
        <tbody>
          {points.map((point) => (
            <tr key={point.month}>
              <td>{point.month}</td>
              <td>{point.transaction_count}</td>
              <td>{point.anomaly_count}</td>
              <td>{point.mean_risk_score ?? "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function TopFindingsWidget({ data }: { data: DashboardData }) {
  const findings = data.top_findings ?? [];
  if (findings.length === 0) {
    return <p className="muted">No findings yet.</p>;
  }
  return (
    <table className="data">
      <thead>
        <tr>
          <th>Finding</th>
          <th>Severity</th>
          <th>Status</th>
        </tr>
      </thead>
      <tbody>
        {findings.map((finding) => (
          <tr key={finding.id}>
            <td>{finding.title}</td>
            <td>{finding.severity}</td>
            <td>{finding.status}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
