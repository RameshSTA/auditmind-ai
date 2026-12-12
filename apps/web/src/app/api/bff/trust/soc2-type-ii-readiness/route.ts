import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { TrustReadinessTracker } from "@/lib/types";

/** GET → the SOC 2 Type II readiness tracker (Wave E). */
export function GET() {
  return withSession(async (persona) => {
    const tracker = await apiFetch<TrustReadinessTracker>(
      persona,
      "/v1/trust/soc2-type-ii-readiness",
    );
    return NextResponse.json(tracker);
  });
}
