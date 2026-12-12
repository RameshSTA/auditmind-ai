import { NextResponse } from "next/server";

import { agentApiFetch } from "@/server/agent-api-client";
import { withSession } from "@/server/bff";
import type { StandingCase } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the standing Q&A evaluation set itself: the six labelled questions, split by query
 * type, with the fragments a correct retrieval must surface. The test set is customer-visible,
 * so the UI lists it next to the numbers it produces. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const cases = await agentApiFetch<StandingCase[]>(
      persona,
      `/v1/engagements/${engagementId}/evals/standing-cases`,
    );
    return NextResponse.json(cases);
  });
}
