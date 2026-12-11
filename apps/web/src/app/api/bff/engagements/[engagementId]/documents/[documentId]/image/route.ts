import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { ImageAsset } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; documentId: string }>;
}

/** GET → image provenance for one image document (Wave A, apps/api ingestion). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, documentId } = await context.params;
    const asset = await apiFetch<ImageAsset>(
      persona,
      `/v1/engagements/${engagementId}/documents/${documentId}/image`,
    );
    return NextResponse.json(asset);
  });
}
