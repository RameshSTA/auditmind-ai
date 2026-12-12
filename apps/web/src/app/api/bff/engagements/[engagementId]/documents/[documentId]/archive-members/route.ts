import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { ArchiveMember } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; documentId: string }>;
}

/** GET → the members of one uploaded ZIP archive (Wave A, apps/api ingestion). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, documentId } = await context.params;
    const members = await apiFetch<ArchiveMember[]>(
      persona,
      `/v1/engagements/${engagementId}/documents/${documentId}/archive-members`,
    );
    return NextResponse.json(members);
  });
}
