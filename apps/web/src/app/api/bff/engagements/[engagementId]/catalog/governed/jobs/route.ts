import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { ScheduledJob } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → scheduled jobs for the engagement (apps/api catalog/governed). */
export function GET(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const { searchParams } = new URL(request.url);
    const jobs = await apiFetch<ScheduledJob[]>(
      persona,
      `/v1/engagements/${engagementId}/catalog/governed/jobs`,
      { searchParams: { kind: searchParams.get("kind") ?? undefined } },
    );
    return NextResponse.json(jobs);
  });
}

/** POST → define a scheduled job (apps/api catalog/governed). */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const body = (await request.json()) as Record<string, unknown>;
    const job = await apiFetch<ScheduledJob>(
      persona,
      `/v1/engagements/${engagementId}/catalog/governed/jobs`,
      { method: "POST", body },
    );
    return NextResponse.json(job, { status: 201 });
  });
}
