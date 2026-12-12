import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { PbcRequest } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; templateId: string }>;
}

/** POST → copy a template into a new period as draft requests. */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, templateId } = await context.params;
    const request_body = (await request.json()) as unknown;
    const result = await apiFetch<{ requests: PbcRequest[]; count: number; note: string }>(
      persona,
      `/v1/engagements/${engagementId}/pbc/templates/${templateId}/roll-forward`,
      { method: "POST", body: request_body },
    );
    return NextResponse.json(result);
  });
}
