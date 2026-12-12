"use client";

/**
 * Dashboards section — configurable risk dashboards (Phase 4).
 *
 * A dashboard is a saved list of widgets (heatmap, vendor network, trends,
 * top findings); the numbers are always computed live from the engagement's
 * real tables, never stored. Sharing issues a token link (`/shared/dashboards/<token>`)
 * anyone can open read-only; unsharing clears the token, so the old link stops
 * working immediately.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { DashboardWidgets } from "@/components/DashboardWidgets";
import { ErrorNotice, SkeletonCards } from "@/components/ui";
import { useToast } from "@/components/Toast";
import { bffDelete, bffGet, bffPatch, bffPost } from "@/lib/client-api";
import type {
  DashboardConfig,
  DashboardData,
  DashboardWidget,
  DashboardWidgetType,
  GoldMarts,
} from "@/lib/types";

const WIDGET_OPTIONS: { type: DashboardWidgetType; defaultTitle: string }[] = [
  { type: "heatmap", defaultTitle: "Anomaly heatmap" },
  { type: "vendor_network", defaultTitle: "Vendor network" },
  { type: "trends", defaultTitle: "Monthly trends" },
  { type: "top_findings", defaultTitle: "Top findings" },
];

export function DashboardsPanel({ engagementId }: { engagementId: string }) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [name, setName] = useState("");
  const [selectedTypes, setSelectedTypes] = useState<DashboardWidgetType[]>(["heatmap", "trends"]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [shareUrl, setShareUrl] = useState<string | null>(null);

  const dashboardsQuery = useQuery({
    queryKey: ["dashboards", engagementId],
    queryFn: () =>
      bffGet<DashboardConfig[]>(`/api/bff/engagements/${engagementId}/dashboards`),
  });
  const dataQuery = useQuery({
    queryKey: ["dashboard-data", engagementId, selectedId],
    queryFn: () =>
      bffGet<{ dashboard: DashboardConfig; data: DashboardData }>(
        `/api/bff/engagements/${engagementId}/dashboards/${selectedId}/data`,
      ),
    enabled: selectedId !== null,
  });

  const goldMartsQuery = useQuery({
    queryKey: ["gold-marts", engagementId],
    queryFn: () =>
      bffGet<GoldMarts>(`/api/bff/engagements/${engagementId}/analytics/gold-marts`),
  });

  const invalidate = () =>
    void queryClient.invalidateQueries({ queryKey: ["dashboards", engagementId] });
  const create = useMutation({
    mutationFn: (body: { name: string; widgets: DashboardWidget[] }) =>
      bffPost<DashboardConfig>(`/api/bff/engagements/${engagementId}/dashboards`, body),
    onSuccess: (dashboard) => {
      setName("");
      toast.show("Dashboard created.");
      setSelectedId(dashboard.id);
      invalidate();
    },
  });
  const remove = useMutation({
    mutationFn: (id: string) =>
      bffDelete(`/api/bff/engagements/${engagementId}/dashboards/${id}`),
    onSuccess: (_, id) => {
      if (selectedId === id) setSelectedId(null);
      toast.show("Dashboard deleted.");
      invalidate();
    },
  });
  const share = useMutation({
    mutationFn: (id: string) =>
      bffPost<DashboardConfig>(
        `/api/bff/engagements/${engagementId}/dashboards/${id}/share`,
        {},
      ),
    onSuccess: (dashboard) => {
      toast.show("Dashboard shared.");
      invalidate();
      if (typeof window !== "undefined" && dashboard.share_token) {
        setShareUrl(
          `${window.location.origin}/shared/dashboards/${dashboard.share_token}`,
        );
      }
    },
  });
  const unshare = useMutation({
    mutationFn: (id: string) =>
      bffPost<DashboardConfig>(
        `/api/bff/engagements/${engagementId}/dashboards/${id}/unshare`,
        {},
      ),
    onSuccess: () => {
      setShareUrl(null);
      toast.show("Dashboard unshared — the old link no longer works.");
      invalidate();
    },
  });
  const updateWidgets = useMutation({
    mutationFn: (body: { id: string; widgets: DashboardWidget[] }) =>
      bffPatch<DashboardConfig>(
        `/api/bff/engagements/${engagementId}/dashboards/${body.id}`,
        { widgets: body.widgets },
      ),
    onSuccess: () => {
      toast.show("Dashboard widgets updated.");
      void queryClient.invalidateQueries({
        queryKey: ["dashboard-data", engagementId, selectedId],
      });
      invalidate();
    },
  });

  const toggleType = (type: DashboardWidgetType) =>
    setSelectedTypes((prev) =>
      prev.includes(type) ? prev.filter((t) => t !== type) : [...prev, type],
    );

  const selected = dashboardsQuery.data?.find((d) => d.id === selectedId) ?? null;

  return (
    <div className="panel-stack">
      <section aria-label="Gold-mart analytics">
        <h2>Gold-mart analytics</h2>
        <p className="muted">
          Live aggregates from the ETL gold marts — the same Spark SQL the pipelines run,
          computed on demand from this engagement&apos;s real tables.
        </p>
        {goldMartsQuery.isPending ? (
          <SkeletonCards count={1} />
        ) : goldMartsQuery.isError ? (
          <ErrorNotice error={goldMartsQuery.error} />
        ) : goldMartsQuery.data ? (
          <div className="panel-stack">
            <p className="muted text-xs">
              Generated {new Date(goldMartsQuery.data.generated_at).toLocaleString("en-AU", { dateStyle: "medium", timeStyle: "short" })}.
            </p>
            <div className="grid gap-4 md:grid-cols-2">
              <div>
                <h3>Findings by severity</h3>
                <table className="data" aria-label="Findings by severity">
                  <thead>
                    <tr>
                      <th>Severity</th>
                      <th>Findings</th>
                    </tr>
                  </thead>
                  <tbody>
                    {goldMartsQuery.data.findings_by_severity.map((row) => (
                      <tr key={row.severity}>
                        <td>{row.severity}</td>
                        <td>{row.finding_count}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <div>
                <h3>Risk by vendor</h3>
                <table className="data" aria-label="Risk by vendor">
                  <thead>
                    <tr>
                      <th>Vendor</th>
                      <th>Txns</th>
                      <th>Mean amount</th>
                      <th>Max amount</th>
                    </tr>
                  </thead>
                  <tbody>
                    {goldMartsQuery.data.risk_by_vendor.map((row) => (
                      <tr key={row.vendor}>
                        <td>{row.vendor}</td>
                        <td>{row.txn_count}</td>
                        <td>{row.mean_amount === null ? "—" : row.mean_amount.toFixed(2)}</td>
                        <td>{row.max_amount === null ? "—" : row.max_amount.toFixed(2)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
            <div>
              <h3>Top findings</h3>
              {goldMartsQuery.data.top_findings.length === 0 ? (
                <p className="muted">No findings yet.</p>
              ) : (
                <ul>
                  {goldMartsQuery.data.top_findings.map((finding) => (
                    <li key={finding.id}>
                      {finding.title} — {finding.severity} · {finding.status}
                    </li>
                  ))}
                </ul>
              )}
            </div>
            <div>
              <h3>Monthly trends</h3>
              <table className="data" aria-label="Monthly trends">
                <thead>
                  <tr>
                    <th>Month</th>
                    <th>Transactions</th>
                    <th>Anomalies</th>
                    <th>Mean risk score</th>
                  </tr>
                </thead>
                <tbody>
                  {goldMartsQuery.data.trends.map((row) => (
                    <tr key={row.month}>
                      <td>{row.month}</td>
                      <td>{row.transaction_count}</td>
                      <td>{row.anomaly_count}</td>
                      <td>
                        {row.mean_risk_score === null ? "—" : row.mean_risk_score.toFixed(2)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        ) : null}
      </section>

      <form
        className="panel-stack"
        onSubmit={(e) => {
          e.preventDefault();
          create.mutate({
            name: name.trim(),
            widgets: WIDGET_OPTIONS.filter((o) => selectedTypes.includes(o.type)).map(
              (o) => ({ type: o.type, title: o.defaultTitle }),
            ),
          });
        }}
      >
        <h3>Create a dashboard</h3>
        <label>
          Name
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="Risk overview"
            required
          />
        </label>
        <fieldset>
          <legend>Widgets</legend>
          {WIDGET_OPTIONS.map((option) => (
            <label key={option.type}>
              <input
                type="checkbox"
                checked={selectedTypes.includes(option.type)}
                onChange={() => toggleType(option.type)}
              />{" "}
              {option.defaultTitle}
            </label>
          ))}
        </fieldset>
        <div>
          <button
            type="submit"
            disabled={create.isPending || !name.trim() || selectedTypes.length === 0}
          >
            {create.isPending ? "Creating…" : "Create dashboard"}
          </button>
        </div>
        {create.isError && <ErrorNotice error={create.error} />}
      </form>

      {dashboardsQuery.isPending && <SkeletonCards />}
      {dashboardsQuery.isError && <ErrorNotice error={dashboardsQuery.error} />}
      {dashboardsQuery.data !== undefined && (
        <table className="data">
          <thead>
            <tr>
              <th>Name</th>
              <th>Widgets</th>
              <th>Shared</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {dashboardsQuery.data.map((dashboard) => (
              <tr
                key={dashboard.id}
                className={selectedId === dashboard.id ? "row-selected" : undefined}
              >
                <td>{dashboard.name}</td>
                <td>{dashboard.widgets.map((w) => w.title).join(", ")}</td>
                <td>{dashboard.is_shared ? "shared" : "—"}</td>
                <td>
                  <button type="button" onClick={() => setSelectedId(dashboard.id)}>
                    Open
                  </button>{" "}
                  <button
                    type="button"
                    disabled={share.isPending}
                    onClick={() => share.mutate(dashboard.id)}
                  >
                    Share
                  </button>{" "}
                  {dashboard.is_shared && (
                    <button
                      type="button"
                      disabled={unshare.isPending}
                      onClick={() => unshare.mutate(dashboard.id)}
                    >
                      Unshare
                    </button>
                  )}{" "}
                  <button
                    type="button"
                    disabled={remove.isPending}
                    onClick={() => remove.mutate(dashboard.id)}
                  >
                    Delete
                  </button>
                </td>
              </tr>
            ))}
            {dashboardsQuery.data.length === 0 && (
              <tr>
                <td colSpan={4}>No dashboards yet — create one above.</td>
              </tr>
            )}
          </tbody>
        </table>
      )}
      {shareUrl !== null && (
        <p>
          Share link: <a href={shareUrl}>{shareUrl}</a> — anyone with the link
          sees the aggregates read-only.
        </p>
      )}
      {(share.isError || unshare.isError || remove.isError) && (
        <ErrorNotice
          error={share.isError ? share.error : unshare.isError ? unshare.error : remove.error}
        />
      )}

      {selected !== null && (
        <div className="panel-stack">
          <h3>{selected.name}</h3>
          <fieldset>
            <legend>Edit widgets</legend>
            {WIDGET_OPTIONS.map((option) => {
              const included = selected.widgets.some((w) => w.type === option.type);
              return (
                <label key={option.type}>
                  <input
                    type="checkbox"
                    checked={included}
                    onChange={() => {
                      const next = included
                        ? selected.widgets.filter((w) => w.type !== option.type)
                        : [
                            ...selected.widgets,
                            { type: option.type, title: option.defaultTitle },
                          ];
                      updateWidgets.mutate({ id: selected.id, widgets: next });
                    }}
                  />{" "}
                  {option.defaultTitle}
                </label>
              );
            })}
          </fieldset>
          {updateWidgets.isError && <ErrorNotice error={updateWidgets.error} />}
          {dataQuery.isPending && <SkeletonCards />}
          {dataQuery.isError && <ErrorNotice error={dataQuery.error} />}
          {dataQuery.data !== undefined && (
            <DashboardWidgets widgets={selected.widgets} data={dataQuery.data.data} />
          )}
        </div>
      )}
    </div>
  );
}
