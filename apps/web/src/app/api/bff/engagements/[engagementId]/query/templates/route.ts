import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the query templates this engagement may run (apps/api query). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const templates = await apiFetch<Record<string, unknown>[]>(
      persona,
      `/v1/engagements/${engagementId}/query/templates`,
    );
    return NextResponse.json(templates);
  });
}
