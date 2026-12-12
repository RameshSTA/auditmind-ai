import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { RuleCatalog } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the rule catalog (definition, threshold, population, expected false-positive rate)
 * merged with this engagement's measured precision/recall from the standing eval. Benford is
 * never given a precision/recall — its entry carries the population-level reliability note. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const catalog = await apiFetch<RuleCatalog>(
      persona,
      `/v1/engagements/${engagementId}/risk/rules`,
    );
    return NextResponse.json(catalog);
  });
}
