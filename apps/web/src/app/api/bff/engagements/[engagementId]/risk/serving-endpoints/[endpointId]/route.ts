import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { ModelEndpoint } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; endpointId: string }>;
}

/** GET → one serving endpoint. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, endpointId } = await context.params;
    const endpoint = await apiFetch<ModelEndpoint>(
      persona,
      `/v1/engagements/${engagementId}/risk/serving-endpoints/${endpointId}`,
    );
    return NextResponse.json(endpoint);
  });
}
