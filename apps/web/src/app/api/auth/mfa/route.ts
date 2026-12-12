/**
 * Second step of a password sign-in that required MFA: verifies the authenticator-app code (or
 * a single-use recovery code) against the challenge from `/api/auth/login`, then establishes
 * the session exactly as a completed password login does.
 */
import { NextResponse } from "next/server";

import { ApiError, publicApiFetch } from "@/server/api-client";
import type { AuthIdentity } from "@/lib/types";
import { setSessionFromIdentity } from "@/server/session";

export async function POST(request: Request) {
  const body = await request.json().catch(() => null);
  if (
    !body ||
    typeof body.challenge_id !== "string" ||
    (typeof body.code !== "string" && typeof body.recovery_code !== "string")
  ) {
    return NextResponse.json(
      {
        title: "Invalid request",
        status: 400,
        detail: "challenge_id and a code (or recovery code) are required.",
      },
      { status: 400 },
    );
  }

  try {
    const identity = await publicApiFetch<AuthIdentity>("/v1/auth/login/mfa", {
      challenge_id: body.challenge_id,
      code: typeof body.code === "string" ? body.code : undefined,
      recovery_code: typeof body.recovery_code === "string" ? body.recovery_code : undefined,
    });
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
