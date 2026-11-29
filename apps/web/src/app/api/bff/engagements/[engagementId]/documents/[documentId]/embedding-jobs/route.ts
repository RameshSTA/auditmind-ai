import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { EmbeddingJob } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; documentId: string }>;
}

/**
 * GET → every embedding job ever started for one document, newest first
 * (apps/api retrieval) — the history a user needs after navigating away from
 * the page that started the job.
 */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, documentId } = await context.params;
    const jobs = await apiFetch<EmbeddingJob[]>(
      persona,
      `/v1/engagements/${engagementId}/documents/${documentId}/embedding-jobs`,
    );
    return NextResponse.json(jobs);
  });
}

/**
 * POST → start an asynchronous embedding job for a document (apps/api retrieval). Returns
 * immediately (202) with the job `pending` — the embedding runs as a background task; poll
 * `GET .../embedding-jobs/{job_id}` for the outcome. A re-run of an already-embedded document
 * inserts 0 new rows and still succeeds.
 */
export function POST(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, documentId } = await context.params;
    const job = await apiFetch<EmbeddingJob>(
      persona,
      `/v1/engagements/${engagementId}/documents/${documentId}/embeddings/jobs`,
      { method: "POST" },
    );
    return NextResponse.json(job, { status: 202 });
  });
}
