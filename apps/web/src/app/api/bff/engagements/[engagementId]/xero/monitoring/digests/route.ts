import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { XeroDigest } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → weekly digest history. POST → generates the weekly digest. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const digests = await apiFetch<{ digests: XeroDigest[] }>(
      persona,
      `/v1/engagements/${engagementId}/xero/monitoring/digests`,
    );
    return NextResponse.json(digests);
  });
}

export function POST(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const digest = await apiFetch<XeroDigest>(
      persona,
      `/v1/engagements/${engagementId}/xero/monitoring/digests`,
      { method: "POST" },
    );
    return NextResponse.json(digest);
  });
}
