import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { RegistryPrompt } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the unified prompt registry (apps/api catalog/governed). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const prompts = await apiFetch<RegistryPrompt[]>(
      persona,
      `/v1/engagements/${engagementId}/catalog/governed/registry/prompts`,
    );
    return NextResponse.json(prompts);
  });
}
