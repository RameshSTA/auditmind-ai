import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { DocumentLineage } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; documentId: string }>;
}

/**
 * GET → one document's lineage: the document itself (hash + status) and its chunks in order,
 * with char offsets (apps/api ingestion). Deliberately chunks only — no retrieval tables.
 */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, documentId } = await context.params;
    const lineage = await apiFetch<DocumentLineage>(
      persona,
      `/v1/engagements/${engagementId}/documents/${documentId}/lineage`,
    );
    return NextResponse.json(lineage);
  });
}
