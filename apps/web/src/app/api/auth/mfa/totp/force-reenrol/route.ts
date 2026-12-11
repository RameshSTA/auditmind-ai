/** POST → forced TOTP re-enrolment (only when the old Fernet key is destroyed or lost).
 * Requires the user's password and an audited reason; deletes the enrolment and all recovery
 * codes, so the user must enrol a fresh authenticator app afterwards. */
import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";

export async function POST(request: Request) {
  const body = await request.json().catch(() => null);
  return withSession(async (persona) => {
    await apiFetch<unknown>(persona, "/v1/auth/mfa/totp/force-reenrol", {
      method: "POST",
      body,
    });
    return NextResponse.json({ reenrolment_required: true });
  });
}
