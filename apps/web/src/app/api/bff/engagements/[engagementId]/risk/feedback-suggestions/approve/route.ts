import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { RuleConfig } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** POST → approve one live feedback suggestion and write it into the rule-config store
 * (audit-logged). The API recomputes the suggestion from the current dispositions and refuses a
 * value that no longer matches — approve what the feedback loop actually proposed, nothing else. */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const body = (await request.json()) as {
      rule: string;
      parameter: string;
      suggested_value: number;
    };
    const approved = await apiFetch<RuleConfig>(
      persona,
      `/v1/engagements/${engagementId}/risk/feedback-suggestions/approve`,
      { method: "POST", body },
    );
    return NextResponse.json(approved);
  });
}
