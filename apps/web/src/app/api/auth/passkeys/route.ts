/** GET → the signed-in user's passkeys. */
import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { PasskeySummary } from "@/lib/types";

export function GET() {
  return withSession(async (persona) => {
    const passkeys = await apiFetch<PasskeySummary[]>(persona, "/v1/auth/passkeys");
    return NextResponse.json(passkeys);
  });
}
