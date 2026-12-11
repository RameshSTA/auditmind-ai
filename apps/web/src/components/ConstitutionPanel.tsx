"use client";

import { useQuery } from "@tanstack/react-query";

import { bffGet } from "@/lib/client-api";
import type { ConstitutionPublication } from "@/lib/types";
import { ErrorNotice, SkeletonCards } from "@/components/ui";

/**
 * The Audit Constitution in the Trust Centre (Wave 5): the written
 * principles every investigation is held to, published to buyers.
 * The text is read from the agent service's constitution versions —
 * the single source of truth — so a promoted version appears here
 * with no second edit.
 */
export function ConstitutionPanel({
  initialData,
}: {
  initialData?: ConstitutionPublication;
}) {
  const { data, isLoading, error } = useQuery({
    queryKey: ["trust-constitution"],
    queryFn: () =>
      bffGet<ConstitutionPublication>("/api/bff/trust/constitution"),
    initialData,
  });

  return (
    <section className="panel" aria-labelledby="trust-constitution-heading">
      <h2 id="trust-constitution-heading">Audit Constitution</h2>
      {isLoading ? <SkeletonCards count={1} /> : null}
      {error ? <ErrorNotice error={error} /> : null}
      {data ? (
        <>
          <p className="lede mt-1">
            The principles every AuditMind AI investigation is held to —
            version {data.version}. Enforced in the system prompt, by the
            citation judge, by deterministic hooks, and by human sign-off.
          </p>
          <h3 className="mt-3">Principles</h3>
          <ul className="list-disc pl-5">
            {data.principles.map((principle) => (
              <li key={principle}>{principle}</li>
            ))}
          </ul>
          <h3 className="mt-3">Enforced by</h3>
          <ul className="list-disc pl-5">
            {data.enforced_by.map((point) => (
              <li key={point}>{point}</li>
            ))}
          </ul>
          <h3 className="mt-3">Full text</h3>
          <pre className="whitespace-pre-wrap text-sm">{data.content}</pre>
          {data.published_at ? (
            <p className="muted mt-2 text-xs">
              Published {new Date(data.published_at).toLocaleString("en-AU", { dateStyle: "medium", timeStyle: "short" })}
            </p>
          ) : null}
        </>
      ) : null}
      {!isLoading && !error && !data ? (
        <p className="muted">
          No Audit Constitution has been published yet.
        </p>
      ) : null}
    </section>
  );
}
