import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";

interface RouteContext {
  params: Promise<{ engagementId: string; cellId: string }>;
}

/** PATCH → edit a notebook cell's kind/content (apps/api query). */
export function PATCH(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, cellId } = await context.params;
    const body = (await request.json()) as Record<string, unknown>;
    const cell = await apiFetch<Record<string, unknown>>(
      persona,
      `/v1/engagements/${engagementId}/notebooks/cells/${cellId}`,
      { method: "PATCH", body },
    );
    return NextResponse.json(cell);
  });
}

/** DELETE → remove a notebook cell (apps/api query). */
export function DELETE(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, cellId } = await context.params;
    const result = await apiFetch<Record<string, unknown>>(
      persona,
      `/v1/engagements/${engagementId}/notebooks/cells/${cellId}`,
      { method: "DELETE" },
    );
    return NextResponse.json(result);
  });
}
