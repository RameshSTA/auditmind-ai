import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { PbcPrescreen } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

interface ReviewQueue {
  queue: PbcPrescreen[];
  count: number;
  note: string;
}

/** GET → the prescreen human review queue. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const result = await apiFetch<ReviewQueue>(
      persona,
      `/v1/engagements/${engagementId}/pbc/prescreens/review-queue`,
    );
    return NextResponse.json(result);
  });
}
