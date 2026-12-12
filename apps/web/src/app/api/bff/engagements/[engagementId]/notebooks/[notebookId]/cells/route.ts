import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";

interface RouteContext {
  params: Promise<{ engagementId: string; notebookId: string }>;
}

/** POST → append a cell to a notebook (apps/api query). */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, notebookId } = await context.params;
    const body = (await request.json()) as Record<string, unknown>;
    const cell = await apiFetch<Record<string, unknown>>(
      persona,
      `/v1/engagements/${engagementId}/notebooks/${notebookId}/cells`,
      { method: "POST", body },
    );
    return NextResponse.json(cell, { status: 201 });
  });
}
