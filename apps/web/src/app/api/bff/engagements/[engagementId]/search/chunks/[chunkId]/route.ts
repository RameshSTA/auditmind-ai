import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { ChunkDetail } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; chunkId: string }>;
}

/** GET → one cited chunk with its audit-unit provenance (invoice / contract clause /
 * statement line, page and line offsets) — what the citation viewer renders. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, chunkId } = await context.params;
    const chunk = await apiFetch<ChunkDetail>(
      persona,
      `/v1/engagements/${engagementId}/search/chunks/${chunkId}`,
    );
    return NextResponse.json(chunk);
  });
}
