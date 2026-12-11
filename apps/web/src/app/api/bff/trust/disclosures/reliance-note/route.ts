import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { TrustRelianceNote } from "@/lib/types";

/** GET → the ISA 240 (Revised) / ASA 240 reliance note. */
export function GET() {
  return withSession(async (persona) => {
    const note = await apiFetch<TrustRelianceNote>(
      persona,
      "/v1/trust/disclosures/reliance-note",
    );
    return NextResponse.json(note);
  });
}
