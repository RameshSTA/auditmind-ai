"use client";

/**
 * Wave 8 — the anomaly explanation panel: what the engine flagged, why, in
 * plain language, with the numbers behind it, links to the exact ledger
 * lines, what would disprove it, and a confidence with a "why not
 * higher/lower" note. Every driver comes from the rule engine, the ML
 * ensemble, or ledger facts — the explanation is deterministic, no LLM is
 * involved in producing it, so no reason can be invented. The cost of
 * waiting is the ACFE benchmark (months undetected × $9,900/month),
 * labelled as a benchmark, never a prediction.
 */
import React, { useState } from "react";
import { useQuery } from "@tanstack/react-query";

import { bffGet } from "@/lib/client-api";
import type { AnomalyExplanation } from "@/lib/types";
import { ErrorNotice } from "@/components/ui";

function formatNumber(value: unknown): string {
  if (typeof value === "number") return value.toLocaleString("en-AU");
  if (typeof value === "string" && value.trim() !== "" && !Number.isNaN(Number(value))) {
    return Number(value).toLocaleString("en-AU");
  }
  return String(value);
}

export function AnomalyExplanationView({
  explanation,
}: {
  explanation: AnomalyExplanation;
}) {
  const cost = explanation.cost_of_waiting;
  const llm = explanation.llm_verbalisation;
  return (
    <div className="mt-3 border-t pt-3">
      <p className="mb-2">{explanation.summary}</p>
      {llm && llm.enabled && llm.used && llm.text && (
        <>
          <h4 className="mb-1">In plain language (model verbalisation)</h4>
          <p className="mb-1">{llm.text}</p>
          <p className="muted mb-2 text-[13px]">
            Verbalised by {llm.model_alias} ({llm.prompt_version}
            {llm.cost_usd !== null ? `, $${llm.cost_usd.toFixed(4)}` : ", cost unknown"}
            ). The model only restated the drivers above — every citation
            and number was checked against them before showing.
          </p>
        </>
      )}
      {llm && llm.enabled && !llm.used && (
        <p className="muted mb-2 text-[13px]">
          The model did not verbalise this explanation
          {llm.abstention_reason ? ` (${llm.abstention_reason})` : ""} — the
          deterministic explanation below is shown instead.
        </p>
      )}
      {llm && llm.eval_pending && (
        <p className="muted mb-2 text-[13px]">
          The verbalisation setting changed since the last standing eval —
          the published eval numbers predate it.
        </p>
      )}
      <h4 className="mb-1">Why it was flagged</h4>
      <ul className="mb-2">
        {explanation.drivers.map((driver) => (
          <li key={driver.driver_id} className="mb-1.5">
            <strong>{driver.label}.</strong> {driver.text}{" "}
            <span className="muted">[{driver.driver_id}]</span>
          </li>
        ))}
      </ul>
      <h4 className="mb-1">The numbers</h4>
      <dl className="mb-2 grid grid-cols-2 gap-x-4 gap-y-1">
        {Object.entries(explanation.numbers).map(([key, value]) => (
          <React.Fragment key={key}>
            <dt className="muted">{key.replaceAll("_", " ")}</dt>
            <dd>{formatNumber(value)}</dd>
          </React.Fragment>
        ))}
      </dl>
      {explanation.source_links.length > 0 && (
        <>
          <h4 className="mb-1">Source lines</h4>
          <ul className="mb-2">
            {explanation.source_links.map((link) => (
              <li key={`${link.kind}:${link.subject_id}`}>
                {link.label} ({link.kind}: {link.subject_id})
              </li>
            ))}
          </ul>
        </>
      )}
      {explanation.counter_evidence.length > 0 && (
        <>
          <h4 className="mb-1">What would disprove it</h4>
          <ul className="mb-2">
            {explanation.counter_evidence.map((prompt) => (
              <li key={prompt} className="mb-1">
                {prompt}
              </li>
            ))}
          </ul>
        </>
      )}
      <p className="muted">
        Confidence: <strong>{explanation.confidence}</strong>.{" "}
        {explanation.confidence_note}
      </p>
      {cost && (
        <p className="fine-print">
          Cost of waiting: ${formatNumber(cost.cost_of_waiting_usd ?? "—")} after{" "}
          {formatNumber(cost.months_undetected ?? "—")} month(s) undetected
          (ACFE benchmark, not a prediction)
        </p>
      )}
    </div>
  );
}

export function AnomalyExplanationBox({
  engagementId,
  anomalyId,
}: {
  engagementId: string;
  anomalyId: string;
}) {
  const [open, setOpen] = useState(false);
  const { data, isLoading, error } = useQuery({
    queryKey: ["anomaly-explanation", engagementId, anomalyId],
    queryFn: () =>
      bffGet<AnomalyExplanation>(
        `/api/bff/engagements/${engagementId}/anomalies/${anomalyId}/explanation`,
      ),
    enabled: open,
  });

  return (
    <div>
      <button type="button" className="button" onClick={() => setOpen((v) => !v)}>
        {open ? "Hide why it was flagged" : "Why was it flagged?"}
      </button>
      {open && isLoading && <p className="muted mt-2">Loading explanation…</p>}
      {open && error && <ErrorNotice error={error} />}
      {open && data && <AnomalyExplanationView explanation={data} />}
    </div>
  );
}
