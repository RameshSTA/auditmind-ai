import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { ExperimentRun } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → MLflow-style experiment runs for the engagement. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const runs = await apiFetch<ExperimentRun[]>(
      persona,
      `/v1/engagements/${engagementId}/risk/experiments`,
    );
    return NextResponse.json(runs);
  });
}

/** POST {name, model_name, model_version_id?, params?, metrics?} → start a run (201). */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const body = (await request.json()) as unknown;
    const run = await apiFetch<ExperimentRun>(
      persona,
      `/v1/engagements/${engagementId}/risk/experiments`,
      { method: "POST", body },
    );
    return NextResponse.json(run, { status: 201 });
  });
}
