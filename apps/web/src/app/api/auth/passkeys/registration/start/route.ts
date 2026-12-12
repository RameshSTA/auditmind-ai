/** POST → WebAuthn creation options + challenge id for registering a passkey. */
import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";

export function POST() {
  return withSession(async (persona) => {
    const options = await apiFetch<unknown>(persona, "/v1/auth/passkeys/registration/start", {
      method: "POST",
      body: {},
    });
    return NextResponse.json(options);
  });
}
