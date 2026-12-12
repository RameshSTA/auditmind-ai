"use client";

/**
 * Knowledge Graph — vendor list resolved from this engagement's transactions, plus a vendor-360
 * drill-down (every transaction paid to one vendor). Reads Neo4j through the API's
 * knowledge_graph endpoints; nothing here is a mock graph visualization standing in for real data.
 */
import React, { useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { bffGet, bffPost } from "@/lib/client-api";
import type {
  GraphTestDefinition,
  GraphTestResult,
  Vendor,
  VendorNetwork,
} from "@/lib/types";
import { useToast } from "@/components/Toast";
import { ErrorNotice, SkeletonTable } from "@/components/ui";
import { KnowledgeGraphCanvas } from "@/components/KnowledgeGraphCanvas";

export function KnowledgeGraphPanel({ engagementId }: { engagementId: string }) {
  const [selectedVendorId, setSelectedVendorId] = useState<string | null>(null);
  const [focusLabel, setFocusLabel] = useState<string | null>(null);
  const networkRef = useRef<HTMLElement | null>(null);
  const queryClient = useQueryClient();
  const toast = useToast();
  const vendorsKey = ["kg-vendors", engagementId];

  const { data, isLoading, error } = useQuery({
    queryKey: vendorsKey,
    queryFn: () => bffGet<Vendor[]>(`/api/bff/engagements/${engagementId}/knowledge-graph/vendors`),
  });

  const resolve = useMutation({
    mutationFn: () =>
      bffPost<{ newly_resolved_count: number }>(
        `/api/bff/engagements/${engagementId}/knowledge-graph/resolve`,
      ),
    onSuccess: (result) => {
      toast.show(`Resolved ${result.newly_resolved_count} new vendor(s).`);
      void queryClient.invalidateQueries({ queryKey: vendorsKey });
    },
  });

  return (
    <div className="panel-stack">
      <section>
        <div className="panel-header-row">
          <h2>Vendors</h2>
          <button className="btn" onClick={() => resolve.mutate()} disabled={resolve.isPending}>
            {resolve.isPending ? "Resolving…" : "Resolve vendors"}
          </button>
        </div>
        <p className="lede mt-1">
          Reads this engagement&apos;s transactions, groups them by normalized vendor name, and
          upserts Vendor/Transaction nodes into the graph (Neo4j) — the read model behind the
          graph-centrality signal in Risk &amp; Anomalies. Idempotent and self-healing: safe to
          call again after importing more transactions.
        </p>
        {resolve.error ? (
          <div className="mt-3">
            <ErrorNotice error={resolve.error} />
          </div>
        ) : null}

        {isLoading ? <SkeletonTable rows={3} cols={4} /> : null}
        {error ? (
          <div className="mt-4">
            <ErrorNotice error={error} />
          </div>
        ) : null}
        {data && data.length === 0 ? (
          <p className="muted mt-4">
            No vendors resolved yet. Import transactions on the Risk &amp; Anomalies tab, then
            resolve vendors here.
          </p>
        ) : null}
        {data && data.length > 0 ? (
          <table className="data mt-4">
            <thead>
              <tr>
                <th>Vendor</th>
                <th>Transactions</th>
                <th>Total</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {data.map((vendor) => (
                <tr key={vendor.id}>
                  <td>{vendor.name}</td>
                  <td className="mono">{vendor.transaction_count}</td>
                  <td className="mono">
                    {Object.entries(vendor.total_amount_by_currency)
                      .map(([currency, amount]) => `${amount} ${currency}`)
                      .join(", ") || "—"}
                  </td>
                  <td>
                    <button
                      className="btn"
                      onClick={() => {
                        setSelectedVendorId(vendor.id);
                        // Fly the 3D graph to this vendor, then bring the graph into view — the
                        // vendor's transaction table opens just below it.
                        setFocusLabel(vendor.name);
                        networkRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
                      }}
                    >
                      View network
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : null}
      </section>

      <section ref={networkRef} aria-label="Network explorer" className="panel-stack">
        <h2>Network explorer</h2>
        <p className="muted">
          Every vendor, document, transaction and finding in this engagement, connected. Drag to
          rotate, scroll to zoom, click any node to inspect it.
        </p>
        <KnowledgeGraphCanvas engagementId={engagementId} focusLabel={focusLabel} />
      </section>

      {selectedVendorId ? (
        <div>
          <VendorNetworkSection
            engagementId={engagementId}
            vendorId={selectedVendorId}
            onClose={() => {
              setSelectedVendorId(null);
              setFocusLabel(null);
            }}
          />
        </div>
      ) : null}

      <GraphTestsSection engagementId={engagementId} />
    </div>
  );
}

/**
 * Pre-built graph tests — three citable checks over the vendor graph. Each test returns
 * `exception`, `no_exception`, or `no_data` (never a pass on empty input); an exception shows
 * the graph path it cites. "Create draft findings" turns every exception into a draft finding
 * with the path inside its description, for a human to confirm on the Findings tab.
 */
function GraphTestsSection({ engagementId }: { engagementId: string }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [createFindings, setCreateFindings] = useState(false);
  const { data: definitions, isLoading, error } = useQuery({
    queryKey: ["kg-tests", engagementId],
    queryFn: () =>
      bffGet<GraphTestDefinition[]>(`/api/bff/engagements/${engagementId}/knowledge-graph/tests`),
  });
  const run = useMutation({
    mutationFn: () =>
      bffPost<GraphTestResult[]>(
        `/api/bff/engagements/${engagementId}/knowledge-graph/tests/run`,
        { create_findings: createFindings },
      ),
    onSuccess: (results) => {
      const exceptions = results.reduce((sum, r) => sum + r.exceptions.length, 0);
      toast.show(
        `Graph tests ran — ${exceptions} exception${exceptions === 1 ? "" : "s"} across ${results.length} tests.`,
      );
      void queryClient.invalidateQueries({ queryKey: ["findings", engagementId] });
    },
  });

  return (
    <section>
      <div className="panel-header-row">
        <h2>Graph tests</h2>
        <button className="btn btn-primary" onClick={() => run.mutate()} disabled={run.isPending}>
          {run.isPending ? "Running…" : "Run graph tests"}
        </button>
      </div>
      <p className="lede mt-1">
        Three pre-built tests over the vendor graph: vendor shares a bank account with an
        employee, vendor created by its own approver, and new vendor with a large first payment
        then dormant. Vendor identities come from Neo4j — or the Postgres fallback, honestly
        labelled per test when Neo4j is unreachable.
      </p>
      {isLoading ? <p className="muted mt-4">Loading test definitions…</p> : null}
      {error ? (
        <div className="mt-4">
          <ErrorNotice error={error} />
        </div>
      ) : null}
      {definitions ? (
        <ul className="mt-3 grid gap-2">
          {definitions.map((definition) => (
            <li key={definition.test_id} className="text-[13px]">
              <strong>{definition.name}</strong>
              <span className="muted"> — {definition.description}</span>
            </li>
          ))}
        </ul>
      ) : null}
      <label className="mt-3 flex items-center gap-2 text-[13px]">
        <input
          type="checkbox"
          checked={createFindings}
          onChange={(event) => setCreateFindings(event.target.checked)}
        />
        Create draft findings for every exception (graph path inside each finding)
      </label>
      {run.error ? (
        <div className="mt-3">
          <ErrorNotice error={run.error} />
        </div>
      ) : null}
      {run.data ? (
        <div className="mt-4 grid gap-3">
          {run.data.map((result) => (
            <div className="card" key={result.test_id}>
              <div className="flex items-center gap-2">
                <strong>{result.name}</strong>
                <span
                  className={`chip ${
                    result.verdict === "exception"
                      ? "sev-high"
                      : result.verdict === "no_data"
                        ? "sev-low"
                        : "sev-low"
                  }`}
                >
                  {result.verdict}
                </span>
                <span className="muted text-xs">via {result.graph_source}</span>
              </div>
              <p className="muted mt-1.5 text-[13px]">
                {result.notes} · {result.evaluated_vendor_count} vendor(s) evaluated.
              </p>
              {result.exceptions.map((exception) => (
                <div key={exception.vendor_id} className="mt-2.5 border-t pt-2.5">
                  <div className="mono text-[13px]">{exception.path}</div>
                  <div className="muted mt-1 text-xs">
                    Severity: {exception.severity}
                    {exception.finding_id ? (
                      <> · Draft finding created: <span className="mono">{exception.finding_id.slice(0, 8)}…</span></>
                    ) : null}
                  </div>
                </div>
              ))}
            </div>
          ))}
        </div>
      ) : null}
    </section>
  );
}

function VendorNetworkSection({
  engagementId,
  vendorId,
  onClose,
}: {
  engagementId: string;
  vendorId: string;
  onClose: () => void;
}) {
  const { data, isLoading, error } = useQuery({
    queryKey: ["kg-vendor", engagementId, vendorId],
    queryFn: () =>
      bffGet<VendorNetwork>(
        `/api/bff/engagements/${engagementId}/knowledge-graph/vendors/${vendorId}`,
      ),
  });

  return (
    <section className="fade-in">
      <div className="panel-header-row">
        <h2>{data ? data.name : "Vendor"} — network</h2>
        <button className="btn" onClick={onClose}>
          Close
        </button>
      </div>
      {isLoading ? <p className="muted mt-4">Loading vendor network…</p> : null}
      {error ? (
        <div className="mt-4">
          <ErrorNotice error={error} />
        </div>
      ) : null}
      {data && data.transactions.length === 0 ? (
        <p className="muted mt-4">No transactions on record for this vendor.</p>
      ) : null}
      {data ? (
        <dl className="mt-4 grid gap-1.5 text-[13px]">
          <VendorAttributeRow
            label="Bank account"
            value={data.bank_account_last4 ? `••••${data.bank_account_last4}` : "—"}
            mono
          />
          <VendorAttributeRow label="Created by" value={data.created_by ?? "—"} />
          <VendorAttributeRow label="Approved by" value={data.approved_by ?? "—"} />
          <VendorAttributeRow label="Vendor created" value={data.created_date ?? "—"} />
        </dl>
      ) : null}
      {data && data.transactions.length > 0 ? (
        <table className="data mt-4">
          <thead>
            <tr>
              <th>Transaction</th>
              <th>Amount</th>
              <th>Date</th>
            </tr>
          </thead>
          <tbody>
            {data.transactions.map((t) => (
              <tr key={t.transaction_id}>
                <td className="mono">{t.transaction_id.slice(0, 8)}…</td>
                <td className="mono">
                  {t.amount} {t.currency}
                </td>
                <td className="muted">{t.transaction_date}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
    </section>
  );
}

function VendorAttributeRow({
  label,
  value,
  mono = false,
}: {
  label: string;
  value: string;
  mono?: boolean;
}) {
  return (
    <div className="flex flex-wrap gap-x-3">
      <dt className="muted w-44 shrink-0">{label}</dt>
      <dd className={mono ? "mono" : undefined}>{value}</dd>
    </div>
  );
}
