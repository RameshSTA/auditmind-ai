import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { TrustAutomatedDecisionsDisclosure } from "@/lib/types";

/** GET → the Privacy Act automated-decision disclosure (APP 1.7–1.9). */
export function GET() {
  return withSession(async (persona) => {
    const disclosure = await apiFetch<TrustAutomatedDecisionsDisclosure>(
      persona,
      "/v1/trust/disclosures/automated-decisions",
    );
    return NextResponse.json(disclosure);
  });
}
