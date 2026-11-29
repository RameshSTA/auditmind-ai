import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { EmbeddingJob } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; documentId: string; jobId: string }>;
}

/** GET → one embedding job's status, inserted-row count and error, if it failed (apps/api). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, documentId, jobId } = await context.params;
    const job = await apiFetch<EmbeddingJob>(
      persona,
      `/v1/engagements/${engagementId}/documents/${documentId}/embedding-jobs/${jobId}`,
    );
    return NextResponse.json(job);
  });
}
