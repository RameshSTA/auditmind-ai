/**
 * SSO callback: the provider redirects here with `code` + `state`. The BFF presents the code,
 * the state, and the challenge id from its short-lived cookie to the API, which exchanges the
 * code, verifies the ID token (signature, issuer, audience, nonce), links or provisions the
 * user, and issues a session. Success lands in the workspace; any failure goes back to the
 * login page with an honest error flag — never a half-signed-in state.
 */
import { NextResponse } from "next/server";

import { ApiError, publicApiFetch } from "@/server/api-client";
import type { AuthIdentity } from "@/lib/types";
import { clearSsoChallenge, getSsoChallenge, setSessionFromIdentity } from "@/server/session";

interface RouteContext {
  params: Promise<{ provider: string }>;
}

export async function GET(request: Request, context: RouteContext) {
  const { provider } = await context.params;
  const url = new URL(request.url);
  const code = url.searchParams.get("code");
  const state = url.searchParams.get("state");
  const error = url.searchParams.get("error");
  const sso = await getSsoChallenge();
  await clearSsoChallenge();

  const loginUrl = new URL("/login", request.url);
  if (error || !code || !state || !sso || sso.provider !== provider) {
    loginUrl.searchParams.set("error", "sso_failed");
    return NextResponse.redirect(loginUrl, { status: 303 });
  }

  try {
    const identity = await publicApiFetch<AuthIdentity>(
      `/v1/auth/sso/${provider}/callback`,
      { code, state, challenge_id: sso.challenge_id },
    );
    await setSessionFromIdentity(identity);
    return NextResponse.redirect(new URL("/engagements", request.url), { status: 303 });
  } catch (err) {
    if (err instanceof ApiError) {
      loginUrl.searchParams.set("error", "sso_failed");
      return NextResponse.redirect(loginUrl, { status: 303 });
    }
    loginUrl.searchParams.set("error", "sso_failed");
    return NextResponse.redirect(loginUrl, { status: 303 });
  }
}
