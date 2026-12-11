"use client";

/**
 * Wave 8 — the second-model challenge panel on a finding: the draft is
 * cross-checked by a second model (a different model from the drafter,
 * over the engine-produced drivers only). Agreement, disagreement and the
 * challenge's reasoning summary are stored with the finding and shown here;
 * a disagreement routes to the adjudicator, whose decision is shown beside
 * the challenge. Only high / critical findings may be challenged — the
 * button is not rendered for lower severities.
 */
import React, { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { bffGet, bffPost } from "@/lib/client-api";
import type { Finding, FindingChallengeResponse, SubagentActivity } from "@/lib/types";
import { ErrorNotice } from "@/components/ui";
import { useToast } from "@/components/Toast";

function ChallengeStep({ activity }: { activity: SubagentActivity }) {
  return (
    <li className="mb-2">
      <strong>
        {activity.role} ({activity.model_alias})
      </strong>{" "}
      — {activity.verdict}
      {activity.confidence !== null && activity.confidence !== undefined
        ? ` · confidence ${Math.round(activity.confidence * 100)}%`
        : ""}
      <p className="muted mt-0.5">{activity.summary}</p>
      {activity.challenge_notes ? (
        <p className="muted">{activity.challenge_notes}</p>
      ) : null}
    </li>
  );
}

export function FindingChallengeView({
  challenges,
  routedToAdjudicator,
}: {
  challenges: SubagentActivity[];
  routedToAdjudicator: boolean;
}) {
  if (challenges.length === 0) {
    return <p className="muted">No second-model challenge has been run on this finding yet.</p>;
  }
  return (
    <div>
      <ul>
        {challenges.map((activity) => (
          <ChallengeStep key={activity.id} activity={activity} />
        ))}
      </ul>
      {routedToAdjudicator && (
        <p className="fine-print">
          The challenger disagreed, so this finding was routed to the adjudicator.
        </p>
      )}
    </div>
  );
}

export function FindingChallengeBox({ finding }: { finding: Finding }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const key = ["finding-challenges", finding.engagement_id, finding.id];
  const { data, isLoading, error } = useQuery({
    queryKey: key,
    queryFn: () =>
      bffGet<SubagentActivity[]>(
        `/api/bff/engagements/${finding.engagement_id}/findings/${finding.id}/challenges`,
      ),
  });
  const [drivers, setDrivers] = useState("");
  const challenge = useMutation({
    mutationFn: () =>
      bffPost<FindingChallengeResponse>(
        `/api/bff/engagements/${finding.engagement_id}/findings/${finding.id}/challenges`,
        {
          draft_text: finding.description,
          drivers: drivers
            .split("\n")
            .map((line) => line.trim())
            .filter(Boolean),
          severity: finding.severity,
          draft_model_alias: finding.ai_model_alias ?? "audit-primary",
        },
      ),
    onSuccess: (result) => {
      toast.show(
        result.routed_to_adjudicator
          ? "Second model disagreed — routed to the adjudicator."
          : "Second model agreed with the draft.",
      );
      void queryClient.invalidateQueries({ queryKey: key });
    },
  });

  const canChallenge = finding.severity === "high" || finding.severity === "critical";
  const routed = (data ?? []).some((a) => a.role === "adjudicator");

  return (
    <div className="mt-3 border-t pt-3">
      <h4 className="mb-1">Second-model challenge</h4>
      {isLoading && <p className="muted">Loading challenges…</p>}
      {error && <ErrorNotice error={error} />}
      {data && <FindingChallengeView challenges={data} routedToAdjudicator={routed} />}
      {challenge.error && <ErrorNotice error={challenge.error} />}
      {canChallenge ? (
        <div className="mt-2">
          <label className="inline-field">
            Engine drivers to check the draft against (one per line)
            <textarea
              className="field"
              rows={2}
              value={drivers}
              onChange={(e) => setDrivers(e.target.value)}
              placeholder="e.g. amount $2,321.70 is 5.9× the vendor median"
            />
          </label>
          <button
            type="button"
            className="btn"
            disabled={challenge.isPending || drivers.trim() === ""}
            onClick={() => challenge.mutate()}
          >
            {challenge.isPending ? "Challenging…" : "Run second-model challenge"}
          </button>
          <p className="fine-print">
            A different model re-checks this draft against the drivers only. If it
            disagrees, the finding goes to the adjudicator.
          </p>
        </div>
      ) : (
        <p className="fine-print">
          Second-model challenge is for high / critical findings only.
        </p>
      )}
    </div>
  );
}
