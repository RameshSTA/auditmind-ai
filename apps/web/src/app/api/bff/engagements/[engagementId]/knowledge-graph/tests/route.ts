import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { GraphTestDefinition } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the three pre-built graph tests — id, name, and what each one checks and needs.
 * Static metadata; run them with POST .../tests/run. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const tests = await apiFetch<GraphTestDefinition[]>(
      persona,
      `/v1/engagements/${engagementId}/knowledge-graph/tests`,
    );
    return NextResponse.json(tests);
  });
}
