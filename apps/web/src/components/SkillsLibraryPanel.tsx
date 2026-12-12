"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { bffGet, bffPost } from "@/lib/client-api";
import type { SkillPack } from "@/lib/types";
import { useToast } from "@/components/Toast";
import { ErrorNotice, SkeletonCards } from "@/components/ui";

/**
 * Skills library (Wave 5): versioned procedure packs — a named
 * procedure with steps, checks, and expected evidence. An
 * investigation invokes a skill and the run records which skill
 * version was used, so the procedure behind a finding is reproducible.
 * Invoking needs a run: without one the library is read-only.
 */
export function SkillsLibraryPanel({
  engagementId,
  runId,
  initialData,
}: {
  engagementId?: string;
  runId?: string;
  initialData?: SkillPack[];
}) {
  const [expanded, setExpanded] = useState<string | null>(null);
  const queryClient = useQueryClient();
  const toast = useToast();
  const { data, isLoading, error } = useQuery({
    queryKey: ["skills"],
    queryFn: () => bffGet<SkillPack[]>("/api/bff/skills"),
    initialData,
  });
  const packs = data ?? [];

  const invoke = useMutation({
    mutationFn: (skillName: string) =>
      bffPost(
        `/api/bff/engagements/${engagementId}/agent-runs/${runId}/skills/${skillName}/invoke`,
      ),
    onSuccess: (_result, skillName) => {
      toast.show(`Skill “${skillName}” invoked on this run.`);
      void queryClient.invalidateQueries({ queryKey: ["skills"] });
    },
  });

  return (
    <div className="panel-stack">
      <section>
        <h2>Skills library</h2>
        <p className="lede mt-1">
          Versioned procedure packs. Each skill is a named procedure with
          steps, checks, and the evidence it expects — invoking one on a
          run records exactly which version ran.
        </p>
      </section>
      {isLoading ? <SkeletonCards count={2} /> : null}
      {error ? <ErrorNotice error={error} /> : null}
      {!isLoading && !error && packs.length === 0 ? (
        <p className="muted">No skills published yet.</p>
      ) : null}
      <div className="grid gap-3">
        {packs.map((pack) => (
          <article key={pack.id} className="card">
            <div className="flex items-start justify-between gap-4">
              <div>
                <div className="flex items-center gap-2">
                  <strong>{pack.title}</strong>
                  <span className="muted text-xs">
                    {pack.name} · v{pack.version} · {pack.status}
                  </span>
                </div>
                <p className="mb-1 mt-1.5">{pack.description}</p>
              </div>
              <button
                type="button"
                className="btn shrink-0"
                onClick={() =>
                  setExpanded((current) => (current === pack.id ? null : pack.id))
                }
                aria-expanded={expanded === pack.id}
              >
                {expanded === pack.id ? "Hide steps" : "Show steps"}
              </button>
            </div>
            {expanded === pack.id ? (
              <div className="mt-2">
                <ol className="list-decimal pl-5">
                  {pack.steps.map((step) => (
                    <li key={step.title} className="mb-1">
                      <strong>{step.title}</strong> — {step.instruction}
                      {step.checks.length > 0 ? (
                        <span className="muted">
                          {" "}
                          (checks: {step.checks.join("; ")})
                        </span>
                      ) : null}
                    </li>
                  ))}
                </ol>
                <p className="muted mt-2">
                  Expected evidence: {pack.expected_evidence.join(", ")}
                </p>
              </div>
            ) : null}
            {engagementId && runId ? (
              <div className="mt-2">
                <button
                  type="button"
                  className="btn btn-primary"
                  disabled={invoke.isPending}
                  onClick={() => invoke.mutate(pack.name)}
                >
                  Invoke on this run
                </button>
                {invoke.error ? <ErrorNotice error={invoke.error} /> : null}
              </div>
            ) : null}
          </article>
        ))}
      </div>
    </div>
  );
}
