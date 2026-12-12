import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the engagement's query-run history, newest first (apps/api query). */
export function GET(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const { searchParams } = new URL(request.url);
    const runs = await apiFetch<Record<string, unknown>[]>(
      persona,
      `/v1/engagements/${engagementId}/query/history`,
      {
        searchParams: {
          limit: searchParams.get("limit") ?? undefined,
        },
      },
    );
    return NextResponse.json(runs);
  });
}
