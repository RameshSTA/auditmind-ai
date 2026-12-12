import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { TrustEvalReport } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the engagement's published quarterly eval reports. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const reports = await apiFetch<TrustEvalReport[]>(
      persona,
      `/v1/engagements/${engagementId}/trust/eval-reports`,
    );
    return NextResponse.json(reports);
  });
}

/** POST → publish this quarter's eval report from measured runs. */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const body = (await request.json()) as unknown;
    const created = await apiFetch<TrustEvalReport>(
      persona,
      `/v1/engagements/${engagementId}/trust/eval-reports`,
      { method: "POST", body },
    );
    return NextResponse.json(created);
  });
}
