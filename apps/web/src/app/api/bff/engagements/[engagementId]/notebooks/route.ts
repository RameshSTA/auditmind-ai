import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the engagement's notebooks (apps/api query). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const notebooks = await apiFetch<Record<string, unknown>[]>(
      persona,
      `/v1/engagements/${engagementId}/notebooks`,
    );
    return NextResponse.json(notebooks);
  });
}

/** POST → create a notebook (apps/api query). */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const body = (await request.json()) as Record<string, unknown>;
    const notebook = await apiFetch<Record<string, unknown>>(
      persona,
      `/v1/engagements/${engagementId}/notebooks`,
      { method: "POST", body },
    );
    return NextResponse.json(notebook, { status: 201 });
  });
}
