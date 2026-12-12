import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { ParseReviewItem } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the engagement's pending human review queue (Wave 7, apps/api ingestion). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const items = await apiFetch<ParseReviewItem[]>(
      persona,
      `/v1/engagements/${engagementId}/parse-review-queue`,
    );
    return NextResponse.json(items);
  });
}
