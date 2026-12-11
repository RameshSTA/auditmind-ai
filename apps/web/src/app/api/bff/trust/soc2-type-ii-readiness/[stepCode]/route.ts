import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { TrustReadinessStep } from "@/lib/types";

/** PATCH → Admin / Compliance Manager only: move one readiness step. */
export function PATCH(request: Request, context: { params: Promise<{ stepCode: string }> }) {
  return withSession(async (persona) => {
    const { stepCode } = await context.params;
    const body = (await request.json()) as unknown;
    const updated = await apiFetch<TrustReadinessStep>(
      persona,
      `/v1/trust/soc2-type-ii-readiness/${stepCode}`,
      { method: "PATCH", body },
    );
    return NextResponse.json(updated);
  });
}
