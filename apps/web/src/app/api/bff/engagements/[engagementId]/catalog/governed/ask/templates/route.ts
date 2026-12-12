import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { AskTemplate } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the governed questions "Ask the engagement" can answer (apps/api catalog/governed). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const templates = await apiFetch<AskTemplate[]>(
      persona,
      `/v1/engagements/${engagementId}/catalog/governed/ask/templates`,
    );
    return NextResponse.json(templates);
  });
}
