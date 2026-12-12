import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { AskAnswer } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** POST → ask the engagement in plain language (apps/api catalog/governed). */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const body = (await request.json()) as Record<string, unknown>;
    const answer = await apiFetch<AskAnswer>(
      persona,
      `/v1/engagements/${engagementId}/catalog/governed/ask`,
      { method: "POST", body },
    );
    return NextResponse.json(answer);
  });
}
