/** POST → starts TOTP enrolment: returns the secret + provisioning URI once. */
import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";

export function POST() {
  return withSession(async (persona) => {
    const enrolment = await apiFetch<unknown>(persona, "/v1/auth/mfa/totp/enrol", {
      method: "POST",
      body: {},
    });
    return NextResponse.json(enrolment);
  });
}
