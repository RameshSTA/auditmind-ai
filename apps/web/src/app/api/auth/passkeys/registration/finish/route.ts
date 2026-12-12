/** POST → verifies the attestation and stores the passkey. */
import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";

export async function POST(request: Request) {
  const body = await request.json().catch(() => null);
  return withSession(async (persona) => {
    const credential = await apiFetch<unknown>(
      persona,
      "/v1/auth/passkeys/registration/finish",
      { method: "POST", body },
    );
    return NextResponse.json(credential, { status: 201 });
  });
}
