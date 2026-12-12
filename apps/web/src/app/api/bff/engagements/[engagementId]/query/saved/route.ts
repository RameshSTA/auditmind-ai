import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the engagement's saved queries (apps/api query). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const saved = await apiFetch<Record<string, unknown>[]>(
      persona,
      `/v1/engagements/${engagementId}/query/saved`,
    );
    return NextResponse.json(saved);
  });
}

/** POST → save a named template invocation (apps/api query). */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const body = (await request.json()) as Record<string, unknown>;
    const saved = await apiFetch<Record<string, unknown>>(
      persona,
      `/v1/engagements/${engagementId}/query/saved`,
      { method: "POST", body },
    );
    return NextResponse.json(saved, { status: 201 });
  });
}
