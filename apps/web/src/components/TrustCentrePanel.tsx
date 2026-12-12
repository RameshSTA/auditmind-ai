"use client";

/**
 * Trust Centre — the Trust Pack (Wave 4) in one view: the SOC 2 readiness
 * checklist with the Type II clock, the generated model cards, the
 * published quarterly eval reports, the sub-processor list, the Privacy
 * Act / ISA 240 disclosures, and the SOC 2 report request form. Wave E
 * adds the Type II readiness tracker: the eight real steps from auditor
 * selection to the Type II report, with honest statuses, dates, owners
 * and the auditor's report reference.
 *
 * Every honest state is rendered as it comes from the API: the Type II
 * clock reads "not started" until a window really starts, a model with no
 * measured eval run reports "Not yet measured" instead of a score, prices
 * are labelled INDEX, and the report request form says plainly that no
 * report exists yet. The tracker never claims certification: it reads
 * "not certified" until the auditor's Type II report reference is
 * recorded. Status editing is Admin-only — the editor only
 * renders for callers holding the Admin role on some engagement, and the
 * API enforces it again. Tracker editing is Admin / Compliance Manager
 * only, enforced the same way.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { useToast } from "@/components/Toast";
import { ErrorNotice, SkeletonCards, SkeletonTable } from "@/components/ui";
import { ConstitutionPanel } from "@/components/ConstitutionPanel";
import { bffGet, bffPatch, bffPost } from "@/lib/client-api";
import type {
  Membership,
  TrustAutomatedDecisionsDisclosure,
  TrustChecklist,
  TrustEvalReport,
  TrustModelCard,
  TrustReadinessStep,
  TrustReadinessTracker,
  TrustRelianceNote,
  TrustReportRequest,
  TrustSoc2Control,
  TrustSubProcessors,
} from "@/lib/types";

const CONTROL_STATUS_LABEL: Record<string, string> = {
  not_started: "Not started",
  in_progress: "In progress",
  implemented: "Implemented",
};

const READINESS_STATUS_LABEL: Record<string, string> = {
  not_started: "Not started",
  in_progress: "In progress",
  blocked: "Blocked",
  complete: "Complete",
};

function formatPercent(value: number | null): string {
  if (value === null || value === undefined) return "Not measured";
  return `${(value * 100).toFixed(1)}%`;
}

function formatUsd(value: number | null): string {
  if (value === null || value === undefined) return "Not measured";
  return `$${value.toFixed(4)}`;
}

function formatMs(value: number | null): string {
  if (value === null || value === undefined) return "Not measured";
  return `${Math.round(value).toLocaleString("en-AU")} ms`;
}

export function TrustCentrePanel() {
  return (
    <div className="panel-stack">
      <ChecklistSection />
      <ReadinessTrackerSection />
      <ModelCardsSection />
      <ConstitutionPanel />
      <EvalReportsSection />
      <SubProcessorsSection />
      <DisclosuresSection />
      <ReportRequestSection />
    </div>
  );
}

function useIsAdmin(): boolean {
  const { data } = useQuery({
    queryKey: ["trust-memberships"],
    queryFn: () => bffGet<Membership[]>("/api/bff/engagements"),
  });
  return (data ?? []).some((m) => m.role === "Admin");
}

function ChecklistSection() {
  const isAdmin = useIsAdmin();
  const queryClient = useQueryClient();
  const toast = useToast();
  const { data, isLoading, error } = useQuery({
    queryKey: ["trust-checklist"],
    queryFn: () => bffGet<TrustChecklist>("/api/bff/trust/soc2-checklist"),
  });
  const update = useMutation({
    mutationFn: ({ id, status }: { id: string; status: string }) =>
      bffPatch<TrustSoc2Control>(`/api/bff/trust/soc2-checklist/${id}`, {
        status,
      }),
    onSuccess: () => {
      toast.show("Control status updated — the change is in the audit trail.");
      void queryClient.invalidateQueries({ queryKey: ["trust-checklist"] });
    },
    onError: (err) =>
      toast.show(`Could not update the control: ${err.message}`, "error"),
  });
  return (
    <section className="panel" aria-labelledby="trust-checklist-heading">
      <h2 id="trust-checklist-heading">SOC 2 readiness — checklist</h2>
      {isLoading ? (
        <SkeletonTable rows={6} cols={3} />
      ) : error || !data ? (
        <ErrorNotice error={error ?? "Unknown error."} />
      ) : (
        <>
          <div className="notice warn" role="status">
            <strong>
              SOC 2 Type II: {CONTROL_STATUS_LABEL[data.type_ii.status] ?? data.type_ii.status}
            </strong>
            <div>
              Observation window {data.type_ii.observation_window_months} months —{" "}
              {data.type_ii.note}
            </div>
          </div>
          <p className="muted">
            Each control maps to a Trust Services Criteria family (CC6, CC7,
            CC8, Processing Integrity, Confidentiality) and names the repo
            feature that backs it. Status changes are Admin-only and written
            to the hash-chained audit trail.
          </p>
          <div className="table-scroll">
            <table className="data">
              <thead>
                <tr>
                  <th>Control</th>
                  <th>Criteria</th>
                  <th>Status</th>
                  <th>Evidence</th>
                  {isAdmin ? <th>Change status</th> : null}
                </tr>
              </thead>
              <tbody>
                {data.controls.map((control) => (
                  <tr key={control.id}>
                    <td>
                      <strong>{control.title}</strong>
                      <div className="muted">{control.description}</div>
                    </td>
                    <td>{control.criterion}</td>
                    <td>{CONTROL_STATUS_LABEL[control.status] ?? control.status}</td>
                    <td>
                      <span className="mono">{control.evidence_link}</span>
                      {control.notes ? (
                        <div className="muted">{control.notes}</div>
                      ) : null}
                    </td>
                    {isAdmin ? (
                      <td>
                        <select
                          aria-label={`Status for ${control.title}`}
                          value={control.status}
                          disabled={
                            control.control_code === "SOC2-TYPE-II" ||
                            update.isPending
                          }
                          onChange={(event) =>
                            update.mutate({
                              id: control.id,
                              status: event.target.value,
                            })
                          }
                        >
                          <option value="not_started">Not started</option>
                          <option value="in_progress">In progress</option>
                          <option value="implemented">Implemented</option>
                        </select>
                        {control.control_code === "SOC2-TYPE-II" ? (
                          <div className="muted">
                            The clock moves only when a window really starts.
                          </div>
                        ) : null}
                      </td>
                    ) : null}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </section>
  );
}

function useIsTrustEditor(): boolean {
  const { data } = useQuery({
    queryKey: ["trust-memberships"],
    queryFn: () => bffGet<Membership[]>("/api/bff/engagements"),
  });
  return (data ?? []).some((m) =>
    ["Admin", "ComplianceManager"].includes(m.role),
  );
}

function formatDate(value: string | null): string {
  if (!value) return "—";
  return value.slice(0, 10);
}

/** A date input's value ("2026-12-01") as an ISO datetime the API parses
 * with a timezone, so the service never compares a naive date against
 * the timezone-aware observation window. */
function toIsoDate(value: string): string | undefined {
  return value ? `${value}T00:00:00Z` : undefined;
}

function ReadinessStepEditor({ step }: { step: TrustReadinessStep }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [status, setStatus] = useState(step.status);
  const [owner, setOwner] = useState(step.owner ?? "");
  const [evidenceLink, setEvidenceLink] = useState(step.evidence_link);
  const [reportReference, setReportReference] = useState(
    step.report_reference ?? "",
  );
  const [startedAt, setStartedAt] = useState(formatDate(step.started_at));
  const [completedAt, setCompletedAt] = useState(formatDate(step.completed_at));
  const [months, setMonths] = useState(
    step.observation_months === null ? "" : String(step.observation_months),
  );
  const update = useMutation({
    mutationFn: () =>
      bffPatch<TrustReadinessStep>(
        `/api/bff/trust/soc2-type-ii-readiness/${step.step_code}`,
        {
          status,
          owner: owner.trim() || undefined,
          evidence_link: evidenceLink.trim() || undefined,
          report_reference: reportReference.trim() || undefined,
          started_at: startedAt === "—" ? undefined : toIsoDate(startedAt),
          completed_at:
            completedAt === "—" ? undefined : toIsoDate(completedAt),
          observation_months:
            step.step_code === "observation-window-start" && months !== ""
              ? Number(months)
              : undefined,
        },
      ),
    onSuccess: () => {
      toast.show("Readiness step updated — the change is in the audit trail.");
      void queryClient.invalidateQueries({
        queryKey: ["trust-readiness"],
      });
      void queryClient.invalidateQueries({ queryKey: ["trust-checklist"] });
    },
    onError: (err) =>
      toast.show(`Could not update the step: ${err.message}`, "error"),
  });
  return (
    <div className="grid gap-2">
      <label>
        <span className="muted">Status</span>
        <select
          aria-label={`Status for ${step.title}`}
          value={status}
          disabled={update.isPending}
          onChange={(event) =>
            setStatus(
              event.target.value as TrustReadinessStep["status"],
            )
          }
        >
          <option value="not_started">Not started</option>
          <option value="in_progress">In progress</option>
          <option value="blocked">Blocked</option>
          <option value="complete">Complete</option>
        </select>
      </label>
      <label>
        <span className="muted">Owner</span>
        <input
          aria-label={`Owner for ${step.title}`}
          value={owner}
          disabled={update.isPending}
          onChange={(event) => setOwner(event.target.value)}
          placeholder="Who is running this step?"
        />
      </label>
      <label>
        <span className="muted">Evidence link</span>
        <input
          aria-label={`Evidence link for ${step.title}`}
          value={evidenceLink}
          disabled={update.isPending}
          onChange={(event) => setEvidenceLink(event.target.value)}
          placeholder="Where the evidence lives"
        />
      </label>
      {step.step_code === "type-i-report" ||
      step.step_code === "type-ii-report" ? (
        <label>
          <span className="muted">Auditor report reference</span>
          <input
            aria-label={`Report reference for ${step.title}`}
            value={reportReference}
            disabled={update.isPending}
            onChange={(event) => setReportReference(event.target.value)}
            placeholder="Firm — report id, period covered"
          />
        </label>
      ) : null}
      <label>
        <span className="muted">Started</span>
        <input
          type="date"
          aria-label={`Started date for ${step.title}`}
          value={startedAt === "—" ? "" : startedAt}
          disabled={update.isPending}
          onChange={(event) => setStartedAt(event.target.value)}
        />
      </label>
      <label>
        <span className="muted">Completed</span>
        <input
          type="date"
          aria-label={`Completed date for ${step.title}`}
          value={completedAt === "—" ? "" : completedAt}
          disabled={update.isPending}
          onChange={(event) => setCompletedAt(event.target.value)}
        />
      </label>
      {step.step_code === "observation-window-start" ? (
        <label>
          <span className="muted">Observation window (months, 3–12)</span>
          <input
            type="number"
            min={3}
            max={12}
            aria-label="Observation window in months"
            value={months}
            disabled={update.isPending}
            onChange={(event) => setMonths(event.target.value)}
          />
        </label>
      ) : null}
      <div>
        <button
          type="button"
          disabled={update.isPending}
          onClick={() => update.mutate()}
        >
          Update step
        </button>
      </div>
    </div>
  );
}

function ReadinessTrackerSection() {
  const isEditor = useIsTrustEditor();
  const { data, isLoading, error } = useQuery({
    queryKey: ["trust-readiness"],
    queryFn: () =>
      bffGet<TrustReadinessTracker>("/api/bff/trust/soc2-type-ii-readiness"),
  });
  return (
    <section className="panel" aria-labelledby="trust-readiness-heading">
      <h2 id="trust-readiness-heading">SOC 2 Type II readiness tracker</h2>
      <p className="muted">
        Eight steps, from auditor selection to the Type II report. A step
        can only be marked complete with its evidence recorded — an owner
        and an engagement letter for the auditor, a dated 3–12 month window
        for the observation start, and the auditor&apos;s report reference
        for both reports. The observation period only completes once the
        window has actually ended. Status changes are Admin / Compliance
        Manager only and written to the hash-chained audit trail.
      </p>
      {isLoading ? (
        <SkeletonTable rows={8} cols={3} />
      ) : error || !data ? (
        <ErrorNotice error={error ?? "Unknown error."} />
      ) : (
        <>
          <div className="notice warn" role="status">
            <strong>
              SOC 2 Type II:{" "}
              {data.type_ii.certified
                ? `certified — report ${data.type_ii.report_reference ?? ""}`
                : "not certified — no report exists yet"}
            </strong>
            <div>{data.type_ii.note}</div>
            <div>
              Overall:{" "}
              {READINESS_STATUS_LABEL[data.overall_status] ??
                data.overall_status}{" "}
              · Evidence coverage:{" "}
              {data.evidence_coverage.total -
                data.evidence_coverage.not_started}{" "}
              of {data.evidence_coverage.total} controls started (
              {data.evidence_coverage.implemented} implemented,{" "}
              {data.evidence_coverage.in_progress} in progress,{" "}
              {data.evidence_coverage.not_started} not started)
            </div>
          </div>
          <div className="table-scroll">
            <table className="data">
              <thead>
                <tr>
                  <th>Step</th>
                  <th>Status</th>
                  <th>Owner</th>
                  <th>Dates</th>
                  <th>Evidence / report</th>
                  {isEditor ? <th>Update</th> : null}
                </tr>
              </thead>
              <tbody>
                {data.steps.map((step) => (
                  <tr key={step.id}>
                    <td>
                      <strong>{step.title}</strong>
                      <div className="muted">{step.description}</div>
                      {step.notes ? (
                        <div className="muted">{step.notes}</div>
                      ) : null}
                    </td>
                    <td>
                      {READINESS_STATUS_LABEL[step.status] ?? step.status}
                    </td>
                    <td>{step.owner ?? "—"}</td>
                    <td>
                      <div>{formatDate(step.started_at)}</div>
                      <div className="muted">
                        → {formatDate(step.completed_at)}
                      </div>
                      {step.observation_months !== null ? (
                        <div className="muted">
                          {step.observation_months} months
                        </div>
                      ) : null}
                    </td>
                    <td>
                      {step.evidence_link ? (
                        <span className="mono">{step.evidence_link}</span>
                      ) : (
                        "—"
                      )}
                      {step.report_reference ? (
                        <div className="muted">{step.report_reference}</div>
                      ) : null}
                    </td>
                    {isEditor ? (
                      <td>
                        <ReadinessStepEditor step={step} />
                      </td>
                    ) : null}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </section>
  );
}

function ModelCardsSection() {
  const { data, isLoading, error } = useQuery({
    queryKey: ["trust-model-cards"],
    queryFn: () => bffGet<TrustModelCard[]>("/api/bff/trust/model-cards"),
  });
  return (
    <section className="panel" aria-labelledby="trust-model-cards-heading">
      <h2 id="trust-model-cards-heading">Model cards</h2>
      <p className="muted">
        One card per model in the registry, generated from registry and eval
        data — never hand-written claims. Prices are INDEX data from
        secondary aggregators, labelled as such; re-check the vendor rate
        card before budgeting against them.
      </p>
      {isLoading ? (
        <SkeletonCards />
      ) : error || !data ? (
        <ErrorNotice error={error ?? "Unknown error."} />
      ) : data.length === 0 ? (
        <p className="muted">
          No models are registered yet — cards appear once a model version
          is registered.
        </p>
      ) : (
        <div className="grid gap-3">
          {data.map((card) => (
            <article key={card.alias} className="card">
              <h3>
                {card.alias} — {card.vendor_model_id}
              </h3>
              <p className="muted">
                {card.provider} · {card.role} · {card.status} · residency:{" "}
                {card.residency}
              </p>
              <p>
                <strong>Intended use: </strong>
                {card.intended_use}
              </p>
              <p>
                <strong>Measured eval: </strong>
                {card.eval_scores === null
                  ? "Not yet measured — no eval run is recorded for this version."
                  : `citation precision ${formatPercent(card.eval_scores.citation_precision ?? null)}, ` +
                    `citation recall ${formatPercent(card.eval_scores.citation_recall ?? null)}, ` +
                    `abstention ${formatPercent(card.eval_scores.abstention_rate ?? null)}` +
                    (card.eval_run_id ? ` (run ${card.eval_run_id})` : "")}
              </p>
              <p>
                <strong>Known limits: </strong>
                {card.known_limits}
              </p>
              <p>
                <strong>Data handling: </strong>
                {card.data_handling}
              </p>
              <p>
                <strong>Residency: </strong>
                {card.residency_note}
              </p>
              <p>
                <strong>Pricing ({card.pricing_basis}): </strong>
                {card.index_pricing === null
                  ? "Not priced — cost is unknown, never zero."
                  : `$${card.index_pricing.input_per_million ?? "?"} in / $${card.index_pricing.output_per_million ?? "?"} out per 1M tokens` +
                    (card.pricing_source ? ` — ${card.pricing_source}` : "")}
              </p>
            </article>
          ))}
        </div>
      )}
    </section>
  );
}

function EvalReportsSection() {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [engagementId, setEngagementId] = useState<string>("");
  const [selectedId, setSelectedId] = useState<string>("");
  const { data: memberships } = useQuery({
    queryKey: ["trust-memberships"],
    queryFn: () => bffGet<Membership[]>("/api/bff/engagements"),
  });
  const effectiveEngagement =
    engagementId || memberships?.[0]?.engagement_id || "";
  const isApprover = (memberships ?? []).some((m) =>
    ["ComplianceManager", "CAE"].includes(m.role),
  );
  const { data, isLoading, error } = useQuery({
    queryKey: ["trust-eval-reports", effectiveEngagement],
    queryFn: () =>
      bffGet<TrustEvalReport[]>(
        `/api/bff/engagements/${effectiveEngagement}/trust/eval-reports`,
      ),
    enabled: effectiveEngagement !== "",
  });
  const publish = useMutation({
    mutationFn: () =>
      bffPost<TrustEvalReport>(
        `/api/bff/engagements/${effectiveEngagement}/trust/eval-reports`,
        {},
      ),
    onSuccess: () => {
      toast.show("Eval report published from the latest measured runs.");
      void queryClient.invalidateQueries({
        queryKey: ["trust-eval-reports", effectiveEngagement],
      });
    },
    onError: (err) =>
      toast.show(`Could not publish the report: ${err.message}`, "error"),
  });
  const selected =
    data?.find((r) => r.id === selectedId) ?? data?.[0] ?? null;
  return (
    <section className="panel" aria-labelledby="trust-eval-reports-heading">
      <h2 id="trust-eval-reports-heading">Published eval reports</h2>
      <p className="muted">
        A quarterly report generated from the engagement&apos;s latest
        champion-mode standing eval runs — per-model citation
        precision/recall, abstention rate, false-positive rate, cost per
        task and latency. Publish measured numbers or publish nothing: with
        no measured runs, publication refuses.
      </p>
      {(memberships ?? []).length > 1 ? (
        <label>
          Engagement
          <select
            value={effectiveEngagement}
            onChange={(event) => {
              setEngagementId(event.target.value);
              setSelectedId("");
            }}
          >
            {(memberships ?? []).map((m) => (
              <option key={m.engagement_id} value={m.engagement_id}>
                {m.name} ({m.role})
              </option>
            ))}
          </select>
        </label>
      ) : null}
      {isApprover && effectiveEngagement !== "" ? (
        <p>
          <button
            type="button"
            onClick={() => publish.mutate()}
            disabled={publish.isPending}
          >
            Publish this quarter&apos;s report
          </button>
        </p>
      ) : null}
      {effectiveEngagement === "" ? (
        <p className="muted">
          Your engagements are loading — pick one to see its published eval
          reports.
        </p>
      ) : isLoading ? (
        <SkeletonCards />
      ) : error || !data ? (
        <ErrorNotice error={error ?? "Unknown error."} />
      ) : data.length === 0 ? (
        <p className="muted">
          No eval report is published for this engagement yet. Run the
          standing eval, then publish — the report only ever shows measured
          numbers.
        </p>
      ) : (
        <>
          <label>
            Report
            <select
              value={selected?.id ?? ""}
              onChange={(event) => setSelectedId(event.target.value)}
            >
              {data.map((r) => (
                <option key={r.id} value={r.id}>
                  {r.period} — {r.status}
                </option>
              ))}
            </select>
          </label>
          {selected ? <EvalReportDetail report={selected} /> : null}
        </>
      )}
    </section>
  );
}

function EvalReportDetail({ report }: { report: TrustEvalReport }) {
  return (
    <div className="mt-4 grid gap-4">
      <div className="table-scroll">
        <table className="data">
          <thead>
            <tr>
              <th>Model</th>
              <th>Citation precision</th>
              <th>Citation recall</th>
              <th>Abstention</th>
              <th>False-positive rate</th>
              <th>Cost / task</th>
              <th>Latency p50 / p95</th>
            </tr>
          </thead>
          <tbody>
            {report.per_model.map((row) => (
              <tr key={row.model_alias}>
                <td>
                  <strong>{row.model_alias}</strong>
                  <div className="muted">
                    {row.case_count ?? "—"} cases, {row.pass_count ?? "—"}{" "}
                    passed
                    {row.run_id ? ` · run ${row.run_id}` : ""}
                  </div>
                </td>
                <td>{formatPercent(row.citation_precision)}</td>
                <td>{formatPercent(row.citation_recall)}</td>
                <td>{formatPercent(row.abstention_rate)}</td>
                <td>{formatPercent(row.false_positive_rate)}</td>
                <td>{formatUsd(row.cost_per_task_usd)}</td>
                <td>
                  {formatMs(row.latency_p50_ms)} / {formatMs(row.latency_p95_ms)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div>
        <h3>Method</h3>
        <p className="muted">{report.method}</p>
        <h3>Golden set</h3>
        <p className="muted">{report.golden_set}</p>
        <h3>Known limits</h3>
        <p className="muted">{report.known_limits}</p>
      </div>
    </div>
  );
}

function SubProcessorsSection() {
  const { data, isLoading, error } = useQuery({
    queryKey: ["trust-sub-processors"],
    queryFn: () => bffGet<TrustSubProcessors>("/api/bff/trust/sub-processors"),
  });
  return (
    <section className="panel" aria-labelledby="trust-sub-processors-heading">
      <h2 id="trust-sub-processors-heading">Sub-processors &amp; data residency</h2>
      {isLoading ? (
        <SkeletonTable rows={4} cols={3} />
      ) : error || !data ? (
        <ErrorNotice error={error ?? "Unknown error."} />
      ) : (
        <>
          <p className="muted">{data.basis_note}</p>
          <div className="table-scroll">
            <table className="data">
              <thead>
                <tr>
                  <th>Provider</th>
                  <th>Purpose</th>
                  <th>Trains on your data</th>
                  <th>Retention</th>
                  <th>Residency</th>
                </tr>
              </thead>
              <tbody>
                {data.sub_processors.map((p) => (
                  <tr key={p.id}>
                    <td>
                      <strong>{p.provider}</strong>
                      <div className="muted">{p.data_handled}</div>
                    </td>
                    <td>{p.purpose}</td>
                    <td>
                      {p.trains_on_customer_data === null
                        ? "Does not apply"
                        : p.trains_on_customer_data
                          ? "Yes"
                          : "No"}
                    </td>
                    <td>{p.retention}</td>
                    <td>
                      {p.residency}
                      {p.notes ? <div className="muted">{p.notes}</div> : null}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <h3>{data.isolation.title}</h3>
          <p className="muted">{data.isolation.statement}</p>
        </>
      )}
    </section>
  );
}

function DisclosuresSection() {
  const decisions = useQuery({
    queryKey: ["trust-disclosure-decisions"],
    queryFn: () =>
      bffGet<TrustAutomatedDecisionsDisclosure>(
        "/api/bff/trust/disclosures/automated-decisions",
      ),
  });
  const reliance = useQuery({
    queryKey: ["trust-disclosure-reliance"],
    queryFn: () =>
      bffGet<TrustRelianceNote>("/api/bff/trust/disclosures/reliance-note"),
  });
  return (
    <section className="panel" aria-labelledby="trust-disclosures-heading">
      <h2 id="trust-disclosures-heading">Disclosures</h2>
      {decisions.isLoading || reliance.isLoading ? (
        <SkeletonCards />
      ) : decisions.error || !decisions.data ? (
        <ErrorNotice error={decisions.error ?? "Unknown error."} />
      ) : reliance.error || !reliance.data ? (
        <ErrorNotice error={reliance.error ?? "Unknown error."} />
      ) : (
        <>
          <h3>
            {decisions.data.title} — effective {decisions.data.effective_from}
          </h3>
          <p className="muted">{decisions.data.summary}</p>
          {decisions.data.decision_types.map((d) => (
            <p key={d.decision}>
              <strong>{d.decision}: </strong>
              {d.what_happens}
            </p>
          ))}
          <p>
            <strong>Personal information used: </strong>
            {decisions.data.personal_information_used.join(" ")}
          </p>
          <p className="muted">{decisions.data.human_review}</p>
          <p className="muted">{decisions.data.small_business_note}</p>
          <h3>
            {reliance.data.title} — {reliance.data.effective_scope}
          </h3>
          <p className="muted">{reliance.data.summary}</p>
          <p>
            <strong>An auditor can rely on: </strong>
          </p>
          <ul>
            {reliance.data.can_rely_on.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
          <p>
            <strong>What the tool cannot do: </strong>
          </p>
          <ul>
            {reliance.data.cannot_rely_on.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
          <p className="muted">{reliance.data.isa_500_note}</p>
        </>
      )}
    </section>
  );
}

function ReportRequestSection() {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [organisation, setOrganisation] = useState("");
  const create = useMutation({
    mutationFn: () =>
      bffPost<TrustReportRequest>("/api/bff/trust/report-requests", {
        requester_name: name,
        requester_email: email,
        organisation,
      }),
    onSuccess: () => {
      toast.show(
        "Request recorded. There is no report to send yet — you will hear back once a Type II observation completes.",
      );
      setName("");
      setEmail("");
      setOrganisation("");
      void queryClient.invalidateQueries({ queryKey: ["trust-report-requests"] });
    },
    onError: (err) =>
      toast.show(`Could not record the request: ${err.message}`, "error"),
  });
  return (
    <section className="panel" aria-labelledby="trust-report-request-heading">
      <h2 id="trust-report-request-heading">Request the SOC 2 report</h2>
      <p className="muted">
        The report is requestable under NDA — but no SOC 2 Type II report
        exists yet, because the observation window has not run. This form
        records your request; it does not promise a report that does not
        exist.
      </p>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          create.mutate();
        }}
      >
        <label>
          Your name
          <input
            value={name}
            onChange={(event) => setName(event.target.value)}
            required
            placeholder="Pat Example"
          />
        </label>
        <label>
          Work email
          <input
            type="email"
            value={email}
            onChange={(event) => setEmail(event.target.value)}
            required
            placeholder="pat@example.com"
          />
        </label>
        <label>
          Organisation
          <input
            value={organisation}
            onChange={(event) => setOrganisation(event.target.value)}
            required
            placeholder="Example Audit"
          />
        </label>
        <p>
          <button type="submit" disabled={create.isPending}>
            Record my request
          </button>
        </p>
      </form>
    </section>
  );
}
