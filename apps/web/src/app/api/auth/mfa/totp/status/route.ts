/** GET → whether authenticator-app sign-in is enabled, and recovery codes remaining. */
import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { TotpStatus } from "@/lib/types";

export function GET() {
  return withSession(async (persona) => {
    const status = await apiFetch<TotpStatus>(persona, "/v1/auth/mfa/totp/status");
    return NextResponse.json(status);
  });
}
