/** POST → disables TOTP (requires a current code, so a stolen session alone can't strip MFA). */
import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";

export async function POST(request: Request) {
  const body = await request.json().catch(() => null);
  return withSession(async (persona) => {
    await apiFetch<unknown>(persona, "/v1/auth/mfa/totp/disable", {
      method: "POST",
      body,
    });
    return NextResponse.json({ disabled: true });
  });
}
