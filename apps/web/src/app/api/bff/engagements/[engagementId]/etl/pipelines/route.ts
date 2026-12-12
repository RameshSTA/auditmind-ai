import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { EtlPipeline } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → Spark SQL pipeline definitions for the engagement. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const pipelines = await apiFetch<EtlPipeline[]>(
      persona,
      `/v1/engagements/${engagementId}/etl/pipelines`,
    );
    return NextResponse.json(pipelines);
  });
}

/** POST → create a pipeline definition (201). */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const body = (await request.json()) as unknown;
    const created = await apiFetch<EtlPipeline>(
      persona,
      `/v1/engagements/${engagementId}/etl/pipelines`,
      { method: "POST", body },
    );
    return NextResponse.json(created, { status: 201 });
  });
}
