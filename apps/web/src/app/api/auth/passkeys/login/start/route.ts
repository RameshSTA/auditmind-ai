/** POST → WebAuthn request options + challenge id for passkey sign-in (unauthenticated). */
import { NextResponse } from "next/server";

import { ApiError, publicApiFetch } from "@/server/api-client";

export async function POST(request: Request) {
  const body = await request.json().catch(() => null);
  try {
    const options = await publicApiFetch<unknown>("/v1/auth/passkeys/login/start", {
      email: body?.email ?? null,
    });
    return NextResponse.json(options);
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
