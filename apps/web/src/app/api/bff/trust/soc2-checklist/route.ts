import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { TrustChecklist } from "@/lib/types";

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
