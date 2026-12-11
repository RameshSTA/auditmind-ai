import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";

interface RouteContext {
  params: Promise<{ engagementId: string; savedId: string }>;
}

/** GET → one saved query (apps/api query). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, savedId } = await context.params;
    const saved = await apiFetch<Record<string, unknown>>(
      persona,
      `/v1/engagements/${engagementId}/query/saved/${savedId}`,
    );
    return NextResponse.json(saved);
  });
}

/** PATCH → rename or re-bind a saved query (apps/api query). */
export function PATCH(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, savedId } = await context.params;
    const body = (await request.json()) as Record<string, unknown>;
    const saved = await apiFetch<Record<string, unknown>>(
      persona,
      `/v1/engagements/${engagementId}/query/saved/${savedId}`,
      { method: "PATCH", body },
    );
    return NextResponse.json(saved);
  });
}

/** DELETE → soft-delete a saved query (apps/api query). */
export function DELETE(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, savedId } = await context.params;
    const result = await apiFetch<Record<string, unknown>>(
      persona,
      `/v1/engagements/${engagementId}/query/saved/${savedId}`,
      { method: "DELETE" },
    );
    return NextResponse.json(result);
  });
}
