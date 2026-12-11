import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { PbcPrescreen } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; prescreenId: string }>;
}

/** POST → human accept: ingest the upload into the RAG corpus, mark received. */
export function POST(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, prescreenId } = await context.params;
    const result = await apiFetch<PbcPrescreen>(
      persona,
      `/v1/engagements/${engagementId}/pbc/prescreens/${prescreenId}/accept`,
      { method: "POST" },
    );
    return NextResponse.json(result);
  });
}
