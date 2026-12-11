import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { EmbeddingJob } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the engagement-wide embedding queue, newest first (apps/api retrieval). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const jobs = await apiFetch<EmbeddingJob[]>(
      persona,
      `/v1/engagements/${engagementId}/embedding-jobs`,
    );
    return NextResponse.json(jobs);
  });
}
