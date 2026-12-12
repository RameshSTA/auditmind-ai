/** POST → verifies the passkey assertion and establishes the session. */
import { NextResponse } from "next/server";

import { ApiError, publicApiFetch } from "@/server/api-client";
import type { AuthIdentity } from "@/lib/types";
import { setSessionFromIdentity } from "@/server/session";

export async function POST(request: Request) {
  const body = await request.json().catch(() => null);
  if (!body || typeof body.challenge_id !== "string") {
    return NextResponse.json(
      { title: "Invalid request", status: 400, detail: "challenge_id is required." },
      { status: 400 },
    );
  }
  try {
    const identity = await publicApiFetch<AuthIdentity>("/v1/auth/passkeys/login/finish", body);
    await setSessionFromIdentity(identity);
    return NextResponse.json({ ok: true });
  } catch (error) {
    if (error instanceof ApiError) {
      return NextResponse.json(
        error.problem ?? { title: "Sign in failed", status: error.status, detail: error.message },
        { status: error.status },
      );
    }
    return NextResponse.json(
      { title: "Upstream unavailable", status: 502, detail: "Could not reach the API." },
      { status: 502 },
    );
  }
}
