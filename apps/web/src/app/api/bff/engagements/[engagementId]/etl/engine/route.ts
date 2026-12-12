import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → which engine this API process would use for a run (honest labelling). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const engine = await apiFetch<{ engine: string; spark_available: boolean; note: string }>(
      persona,
      `/v1/engagements/${engagementId}/etl/engine`,
    );
    return NextResponse.json(engine);
  });
}
