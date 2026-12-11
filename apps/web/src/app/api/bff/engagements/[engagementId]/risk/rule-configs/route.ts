import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { RuleConfig } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → approved threshold overrides, one per rule that has any. An empty list means the engine
 * runs entirely on its defaults — the rule-config store is written only through feedback-suggestion
 * approval. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const configs = await apiFetch<RuleConfig[]>(
      persona,
      `/v1/engagements/${engagementId}/risk/rule-configs`,
    );
    return NextResponse.json(configs);
  });
}
