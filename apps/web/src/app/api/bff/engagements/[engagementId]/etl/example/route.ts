import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { EtlPipeline } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** POST → seed (idempotently) the built-in AuditMind medallion pipeline (201). */
export function POST(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const pipeline = await apiFetch<EtlPipeline>(
      persona,
      `/v1/engagements/${engagementId}/etl/example`,
      { method: "POST", body: {} },
    );
    return NextResponse.json(pipeline, { status: 201 });
  });
}
