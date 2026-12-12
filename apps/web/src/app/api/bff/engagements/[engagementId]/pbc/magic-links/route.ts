import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { PbcMagicLink } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the magic links issued for the engagement (tokens never shown). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const result = await apiFetch<{ magic_links: PbcMagicLink[] }>(
      persona,
      `/v1/engagements/${engagementId}/pbc/magic-links`,
    );
    return NextResponse.json(result);
  });
}

/** POST → create a magic link for a client (token returned once, here). */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const request_body = (await request.json()) as unknown;
    const result = await apiFetch<PbcMagicLink>(
      persona,
      `/v1/engagements/${engagementId}/pbc/magic-links`,
      { method: "POST", body: request_body },
    );
    return NextResponse.json(result);
  });
}
