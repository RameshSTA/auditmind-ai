import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { TrustModelCard } from "@/lib/types";

/** GET → one generated model card per model in the registry. */
export function GET() {
  return withSession(async (persona) => {
    const cards = await apiFetch<TrustModelCard[]>(
      persona,
      "/v1/trust/model-cards",
    );
    return NextResponse.json(cards);
  });
}
