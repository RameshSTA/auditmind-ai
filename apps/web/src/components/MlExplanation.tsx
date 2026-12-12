"use client";

/**
 * ML explanation — the top-3 plain-English features behind one stored risk score
 * (e.g. "amount 4.2σ above vendor mean; vendor created 6 days before first payment;
 * bank account shared with 2 other vendors"). Fetched on demand from the
 * ml-explanation endpoint; an honest single line when nothing stands out.
 */
import React from "react";
import { useQuery } from "@tanstack/react-query";

import { bffGet } from "@/lib/client-api";
import type { MlExplanation } from "@/lib/types";
import { ErrorNotice } from "@/components/ui";

export function MlExplanationBox({
  engagementId,
  scoreId,
}: {
  engagementId: string;
  scoreId: string;
}) {
  const { data, isLoading, error } = useQuery({
    queryKey: ["ml-explanation", engagementId, scoreId],
    queryFn: () =>
      bffGet<MlExplanation>(
        `/api/bff/engagements/${engagementId}/risk-scores/${scoreId}/ml-explanation`,
      ),
  });

  if (isLoading) return <p className="muted mt-2">Loading explanation…</p>;
  if (error)
    return (
      <div className="mt-2">
        <ErrorNotice error={error} />
      </div>
    );
  if (!data) return null;

  return (
    <div className="mt-2">
      <div className="kicker mb-2">Why this score — top contributing features</div>
      <ol className="grid gap-1.5">
        {data.reasons.map((reason) => (
          <li key={reason.rank} className="flex gap-2 text-[13px]">
            <span className="mono muted">{reason.rank}.</span>
            <span>{reason.text}</span>
          </li>
        ))}
      </ol>
      <p className="muted mt-2 text-xs">
        Score {data.score} · version {data.score_version} · computed{" "}
        {new Date(data.computed_at).toLocaleString("en-AU", { dateStyle: "medium", timeStyle: "short" })}
      </p>
    </div>
  );
}
