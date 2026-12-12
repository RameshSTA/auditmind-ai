import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { EtlRun } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; runId: string }>;
}

/** POST → idempotent re-run: a new run row for the same pipeline (201). */
export function POST(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, runId } = await context.params;
    const run = await apiFetch<EtlRun>(
      persona,
      `/v1/engagements/${engagementId}/etl/runs/${runId}/rerun`,
      { method: "POST", body: {} },
    );
    return NextResponse.json(run, { status: 201 });
  });
}
