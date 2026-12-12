import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { DocumentLayout } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; documentId: string }>;
}

/** GET → one document's layout-aware parse (Wave 7, apps/api ingestion). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, documentId } = await context.params;
    const layout = await apiFetch<DocumentLayout>(
      persona,
      `/v1/engagements/${engagementId}/documents/${documentId}/layout`,
    );
    return NextResponse.json(layout);
  });
}
