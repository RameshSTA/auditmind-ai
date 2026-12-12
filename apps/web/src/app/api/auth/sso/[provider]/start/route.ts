/**
 * Starts SSO sign-in for one provider: asks the API for the authorization URL (OIDC
 * authorization-code + PKCE, with `state`/`nonce` bound server-side), keeps the challenge id in
 * a short-lived httpOnly cookie for the callback, and redirects the browser to the provider.
 */
import { NextResponse } from "next/server";

import { ApiError, publicApiGet } from "@/server/api-client";
import { setSsoChallenge } from "@/server/session";

interface RouteContext {
  params: Promise<{ provider: string }>;
}

export async function GET(_request: Request, context: RouteContext) {
  const { provider } = await context.params;
  if (provider !== "google" && provider !== "microsoft") {
    return NextResponse.json(
      { title: "Invalid request", status: 400, detail: "Unknown sign-in provider." },
      { status: 400 },
    );
  }

  try {
    const start = await publicApiGet<{ authorization_url: string; challenge_id: string }>(
      `/v1/auth/sso/${provider}/start`,
    );
    await setSsoChallenge(start.challenge_id, provider);
    return NextResponse.redirect(start.authorization_url, { status: 302 });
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
