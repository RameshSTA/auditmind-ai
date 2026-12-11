import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";

interface RouteContext {
  params: Promise<{ engagementId: string; cellId: string }>;
}

/** POST → run one notebook cell and persist the result (apps/api query). */
export function POST(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, cellId } = await context.params;
    const run = await apiFetch<Record<string, unknown>>(
      persona,
      `/v1/engagements/${engagementId}/notebooks/cells/${cellId}/run`,
      { method: "POST" },
    );
    return NextResponse.json(run);
  });
}
