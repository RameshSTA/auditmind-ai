import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { ModelEndpoint } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → serving endpoints for the engagement. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const endpoints = await apiFetch<ModelEndpoint[]>(
      persona,
      `/v1/engagements/${engagementId}/risk/serving-endpoints`,
    );
    return NextResponse.json(endpoints);
  });
}

/** POST {name, model_version_id} → create an endpoint (201). Starts `creating`, no URL. */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const body = (await request.json()) as unknown;
    const endpoint = await apiFetch<ModelEndpoint>(
      persona,
      `/v1/engagements/${engagementId}/risk/serving-endpoints`,
      { method: "POST", body },
    );
    return NextResponse.json(endpoint, { status: 201 });
  });
}
