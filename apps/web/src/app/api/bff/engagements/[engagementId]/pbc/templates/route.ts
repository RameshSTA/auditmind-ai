import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { PbcTemplate } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the roll-forward templates for the engagement. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const result = await apiFetch<{ templates: PbcTemplate[] }>(
      persona,
      `/v1/engagements/${engagementId}/pbc/templates`,
    );
    return NextResponse.json(result);
  });
}

/** POST → save a period's request list as a roll-forward template. */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const request_body = (await request.json()) as unknown;
    const result = await apiFetch<PbcTemplate>(
      persona,
      `/v1/engagements/${engagementId}/pbc/templates`,
      { method: "POST", body: request_body },
    );
    return NextResponse.json(result);
  });
}
