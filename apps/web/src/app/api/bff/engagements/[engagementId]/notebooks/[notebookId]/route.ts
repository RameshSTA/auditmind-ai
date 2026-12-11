import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";

interface RouteContext {
  params: Promise<{ engagementId: string; notebookId: string }>;
}

/** GET → one notebook with its cells, in position order (apps/api query). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, notebookId } = await context.params;
    const notebook = await apiFetch<Record<string, unknown>>(
      persona,
      `/v1/engagements/${engagementId}/notebooks/${notebookId}`,
    );
    return NextResponse.json(notebook);
  });
}

/** PATCH → rename a notebook (apps/api query). */
export function PATCH(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, notebookId } = await context.params;
    const body = (await request.json()) as Record<string, unknown>;
    const notebook = await apiFetch<Record<string, unknown>>(
      persona,
      `/v1/engagements/${engagementId}/notebooks/${notebookId}`,
      { method: "PATCH", body },
    );
    return NextResponse.json(notebook);
  });
}

/** DELETE → soft-delete a notebook (apps/api query). */
export function DELETE(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, notebookId } = await context.params;
    const result = await apiFetch<Record<string, unknown>>(
      persona,
      `/v1/engagements/${engagementId}/notebooks/${notebookId}`,
      { method: "DELETE" },
    );
    return NextResponse.json(result);
  });
}
