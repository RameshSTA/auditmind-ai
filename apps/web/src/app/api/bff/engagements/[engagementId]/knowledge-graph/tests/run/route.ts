import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { GraphTestResult } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** POST → run the three pre-built graph tests against the engagement's graph. Each test returns
 * `exception`, `no_exception` or `no_data` (never a pass on empty input). With `create_findings`,
 * every exception becomes a draft finding with the graph path inside its description. */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const body = (await request.json().catch(() => ({}))) as {
      create_findings?: boolean;
      employees?: { name: string; bank_account: string }[];
    };
    const results = await apiFetch<GraphTestResult[]>(
      persona,
      `/v1/engagements/${engagementId}/knowledge-graph/tests/run`,
      { method: "POST", body },
    );
    return NextResponse.json(results);
  });
}
