"use client";

/**
 * Wave 8 — the ACFE benchmarking view: this engagement's open alerts
 * measured against the ACFE 2024 benchmark — median loss for firms of this
 * size, revenue at risk, the three most common schemes ranked by ACFE case
 * frequency, and the benchmark cost of waiting on every open alert.
 *
 * The caveat is shown with every number and repeated in the footer: ACFE is
 * a survey of investigated cases, not a population sample — every figure
 * here is a benchmark for comparison, never a prediction for this client.
 * The industry and size inputs are the client's own context; the scheme
 * ranking is the ACFE *overall* ranking, because ACFE 2024 does not publish
 * per-industry scheme rates.
 */
import React, { useState } from "react";
import { useQuery } from "@tanstack/react-query";

import { bffGet } from "@/lib/client-api";
import type { AcfeBenchmark, XeroQueueItem } from "@/lib/types";
import { ErrorNotice, SkeletonCards } from "@/components/ui";

const SIZE_BANDS = [
  { value: "unknown", label: "Unknown size" },
  { value: "under_100", label: "Under 100 employees" },
  { value: "100_to_999", label: "100–999 employees" },
  { value: "1000_plus", label: "1,000+ employees" },
] as const;

export function AcfeBenchmarkView({
  benchmark,
  queue,
}: {
  benchmark: AcfeBenchmark;
  queue: XeroQueueItem[];
}) {
  return (
    <div>
      <p className="mb-2">{benchmark.client_vs_acfe_median}</p>
      <dl className="mb-2 grid grid-cols-2 gap-x-4 gap-y-1">
        <dt className="muted">ACFE median loss per case ({benchmark.size_band})</dt>
        <dd>${Number(benchmark.median_loss_usd).toLocaleString("en-AU")}</dd>
        <dt className="muted">Median months undetected</dt>
        <dd>{benchmark.median_months_undetected}</dd>
        <dt className="muted">Median loss per month undetected</dt>
        <dd>${Number(benchmark.median_monthly_loss_usd).toLocaleString("en-AU")}</dd>
        {benchmark.revenue_at_risk_usd !== null && (
          <>
            <dt className="muted">Revenue at risk (5% of revenue)</dt>
            <dd>${Number(benchmark.revenue_at_risk_usd).toLocaleString("en-AU")}</dd>
          </>
        )}
        <dt className="muted">Open alerts</dt>
        <dd>{benchmark.open_alerts}</dd>
        <dt className="muted">Total benchmark cost of waiting</dt>
        <dd>${Number(benchmark.total_cost_of_waiting_usd).toLocaleString("en-AU")}</dd>
      </dl>
      <h4 className="mb-1">Most common schemes (ACFE 2024, all industries)</h4>
      <ol className="mb-2">
        {benchmark.schemes_ranked.map((scheme) => (
          <li key={scheme.scheme} className="mb-1">
            <strong>{scheme.label}</strong> — {scheme.case_share_pct}% of cases, median
            loss ${Number(scheme.median_loss_usd).toLocaleString("en-AU")}
          </li>
        ))}
      </ol>
      <p className="fine-print mb-2">{benchmark.schemes_basis}</p>
      <h4 className="mb-1">How fraud is usually detected (ACFE 2024)</h4>
      <ul className="mb-2">
        {benchmark.detection_mix.map((row) => (
          <li key={row.method}>
            {row.label}: {row.share_pct}%
          </li>
        ))}
      </ul>
      <h4 className="mb-1">Cost of waiting per open alert</h4>
      {queue.length === 0 ? (
        <p className="muted">No open alerts.</p>
      ) : (
        <ul className="mb-2">
          {queue.map((item) => (
            <li key={item.anomaly_id} className="mb-1">
              {item.anomaly_type} ({item.severity}):{" "}
              {item.cost_of_waiting
                ? `$${Number(String(item.cost_of_waiting.cost_of_waiting_usd ?? 0)).toLocaleString("en-AU")} after ${String(item.cost_of_waiting.months_undetected ?? "—")} month(s) undetected`
                : "no cost of waiting"}
            </li>
          ))}
        </ul>
      )}
      <p className="fine-print">{benchmark.caveat}</p>
      <p className="fine-print">{benchmark.cost_of_waiting_basis}</p>
    </div>
  );
}

export function AcfeBenchmarkPanel({ engagementId }: { engagementId: string }) {
  const [industry, setIndustry] = useState("");
  const [sizeBand, setSizeBand] = useState("unknown");
  const [revenue, setRevenue] = useState("");
  const [employees, setEmployees] = useState("");
  const [applied, setApplied] = useState({
    industry: "",
    sizeBand: "unknown",
    revenue: "",
    employees: "",
  });

  const query = new URLSearchParams();
  if (applied.industry) query.set("industry", applied.industry);
  if (applied.sizeBand !== "unknown") query.set("size_band", applied.sizeBand);
  if (applied.revenue) query.set("annual_revenue_usd", applied.revenue);
  if (applied.employees) query.set("employees", applied.employees);
  const suffix = query.size > 0 ? `?${query.toString()}` : "";

  const benchmarkQuery = useQuery({
    queryKey: ["acfe-benchmark", engagementId, applied],
    queryFn: () =>
      bffGet<AcfeBenchmark>(
        `/api/bff/engagements/${engagementId}/xero/benchmarks${suffix}`,
      ),
  });
  const queueQuery = useQuery({
    queryKey: ["xero-monitoring-queue", engagementId],
    queryFn: () =>
      bffGet<{
        queue: XeroQueueItem[];
        count: number;
        cost_of_waiting_basis: string;
        triage: string;
      }>(`/api/bff/engagements/${engagementId}/xero/monitoring/queue`),
  });

  return (
    <section className="panel" aria-labelledby="acfe-benchmark-heading">
      <h2 id="acfe-benchmark-heading">Benchmarking — how this client compares</h2>
      <p className="panel-lede">
        Open alerts measured against the ACFE 2024 benchmark for firms like this
        client. A benchmark for comparison, never a prediction.
      </p>
      <form
        className="mb-3 flex flex-wrap gap-2.5"
        onSubmit={(e) => {
          e.preventDefault();
          setApplied({ industry, sizeBand, revenue, employees });
        }}
      >
        <label className="inline-field">
          Industry
          <input
            type="text"
            value={industry}
            onChange={(e) => setIndustry(e.target.value)}
            placeholder="e.g. construction"
          />
        </label>
        <label className="inline-field">
          Size
          <select value={sizeBand} onChange={(e) => setSizeBand(e.target.value)}>
            {SIZE_BANDS.map((band) => (
              <option key={band.value} value={band.value}>
                {band.label}
              </option>
            ))}
          </select>
        </label>
        <label className="inline-field">
          Annual revenue (USD)
          <input
            type="number"
            min={0}
            value={revenue}
            onChange={(e) => setRevenue(e.target.value)}
            placeholder="e.g. 2000000"
          />
        </label>
        <label className="inline-field">
          Employees
          <input
            type="number"
            min={0}
            value={employees}
            onChange={(e) => setEmployees(e.target.value)}
            placeholder="e.g. 40"
          />
        </label>
        <button type="submit" className="btn btn-primary">
          Compare
        </button>
      </form>
      {benchmarkQuery.isLoading && <SkeletonCards />}
      {benchmarkQuery.error && <ErrorNotice error={benchmarkQuery.error} />}
      {queueQuery.error && <ErrorNotice error={queueQuery.error} />}
      {benchmarkQuery.data && (
        <AcfeBenchmarkView
          benchmark={benchmarkQuery.data}
          queue={queueQuery.data?.queue ?? []}
        />
      )}
    </section>
  );
}
