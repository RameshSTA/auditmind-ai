import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";

interface RouteContext {
  params: Promise<{ engagementId: string; cellId: string }>;
}

/** GET → a cell's persisted run history, newest first (apps/api query). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, cellId } = await context.params;
    const runs = await apiFetch<Record<string, unknown>[]>(
      persona,
      `/v1/engagements/${engagementId}/notebooks/cells/${cellId}/runs`,
    );
    return NextResponse.json(runs);
  });
}
