import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { ConstitutionPublication } from "@/lib/types";

/** GET → the active Audit Constitution, published in the Trust Centre. */
export function GET() {
  return withSession(async (persona) => {
    const publication = await apiFetch<ConstitutionPublication>(
      persona,
      "/v1/trust/constitution",
    );
    return NextResponse.json(publication);
  });
}
