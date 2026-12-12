import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { JobRunHistoryEntry } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → one run history across the job machinery (apps/api catalog/governed). */
export function GET(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const { searchParams } = new URL(request.url);
    const history = await apiFetch<JobRunHistoryEntry[]>(
      persona,
      `/v1/engagements/${engagementId}/catalog/governed/jobs/runs`,
      {
        searchParams: {
          kind: searchParams.get("kind") ?? undefined,
          limit: searchParams.get("limit") ?? undefined,
        },
      },
    );
    return NextResponse.json(history);
  });
}
