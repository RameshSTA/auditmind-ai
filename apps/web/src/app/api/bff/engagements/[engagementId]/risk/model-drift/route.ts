import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { ModelDrift } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → score-distribution drift (PSI over quartiles) between the two most recent score versions. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const drift = await apiFetch<ModelDrift>(
      persona,
      `/v1/engagements/${engagementId}/risk/model-drift`,
    );
    return NextResponse.json(drift);
  });
}
