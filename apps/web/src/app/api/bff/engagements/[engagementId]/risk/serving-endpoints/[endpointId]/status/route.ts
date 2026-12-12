import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { ModelEndpoint } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; endpointId: string }>;
}

/** POST {status, url?} → move an endpoint through its lifecycle. */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, endpointId } = await context.params;
    const body = (await request.json()) as unknown;
    const endpoint = await apiFetch<ModelEndpoint>(
      persona,
      `/v1/engagements/${engagementId}/risk/serving-endpoints/${endpointId}/status`,
      { method: "POST", body },
    );
    return NextResponse.json(endpoint);
  });
}
