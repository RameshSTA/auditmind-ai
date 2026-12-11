import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { VisionReading } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; documentId: string }>;
}

/** GET → one document's vision second-reader runs (Wave 7, apps/api ingestion). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, documentId } = await context.params;
    const readings = await apiFetch<VisionReading[]>(
      persona,
      `/v1/engagements/${engagementId}/documents/${documentId}/vision-readings`,
    );
    return NextResponse.json(readings);
  });
}
