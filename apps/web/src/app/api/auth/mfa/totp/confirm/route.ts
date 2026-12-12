/** POST → confirms TOTP enrolment with a code; returns the recovery codes (shown once). */
import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";

export async function POST(request: Request) {
  const body = await request.json().catch(() => null);
  return withSession(async (persona) => {
    const codes = await apiFetch<unknown>(persona, "/v1/auth/mfa/totp/confirm", {
      method: "POST",
      body,
    });
    return NextResponse.json(codes);
  });
}
