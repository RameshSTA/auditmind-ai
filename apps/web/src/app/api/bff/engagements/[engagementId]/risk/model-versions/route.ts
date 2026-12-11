import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { ModelVersion } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the fraud-ensemble registry, newest first (apps/api risk). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const versions = await apiFetch<ModelVersion[]>(
      persona,
      `/v1/engagements/${engagementId}/risk/model-versions`,
    );
    return NextResponse.json(versions);
  });
}

/** POST {version, weights, notes?} → registers a new ensemble version (201). It starts inactive. */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const body = (await request.json()) as unknown;
    const created = await apiFetch<ModelVersion>(
      persona,
      `/v1/engagements/${engagementId}/risk/model-versions`,
      { method: "POST", body },
    );
    return NextResponse.json(created, { status: 201 });
  });
}
