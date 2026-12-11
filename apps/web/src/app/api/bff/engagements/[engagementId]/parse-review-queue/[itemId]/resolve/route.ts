import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { ParseReviewItem } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; itemId: string }>;
}

/** POST → resolve one review-queue item with a human decision (Wave 7). */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, itemId } = await context.params;
    const body = (await request.json()) as unknown;
    const item = await apiFetch<ParseReviewItem>(
      persona,
      `/v1/engagements/${engagementId}/parse-review-queue/${itemId}/resolve`,
      { method: "POST", body },
    );
    return NextResponse.json(item);
  });
}
