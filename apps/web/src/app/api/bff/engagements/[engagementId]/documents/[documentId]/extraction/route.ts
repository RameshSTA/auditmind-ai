import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { DocumentExtraction } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; documentId: string }>;
}

/** GET → one document's recorded invoice extraction, with per-field source snippets (Wave 7). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, documentId } = await context.params;
    const extraction = await apiFetch<DocumentExtraction>(
      persona,
      `/v1/engagements/${engagementId}/documents/${documentId}/extraction`,
    );
    return NextResponse.json(extraction);
  });
}
