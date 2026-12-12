import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { TrustChecklist, TrustSoc2Control } from "@/lib/types";

/** GET → the SOC 2 readiness checklist with the Type II clock. */
export function GET() {
  return withSession(async (persona) => {
    const checklist = await apiFetch<TrustChecklist>(
      persona,
      "/v1/trust/soc2-checklist",
    );
    return NextResponse.json(checklist);
  });
}

/** PATCH → admin-only status change for one control. */
export function PATCH(request: Request, context: { params: Promise<{ controlId: string }> }) {
  return withSession(async (persona) => {
    const { controlId } = await context.params;
    const body = (await request.json()) as unknown;
    const updated = await apiFetch<TrustSoc2Control>(
      persona,
      `/v1/trust/soc2-checklist/${controlId}`,
      { method: "PATCH", body },
    );
    return NextResponse.json(updated);
  });
}
