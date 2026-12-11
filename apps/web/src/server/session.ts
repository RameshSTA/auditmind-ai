/**
 * Server-side session.
 *
 * The browser holds ONLY an httpOnly, SameSite cookie; it never holds a bearer token. In the
 * real design the cookie keys into a server-side session store
 * holding Entra tokens. In this dev stand-in the cookie holds the resolved identity's claims
 * (subject, display name, roles) as JSON — never a token, and never readable by client JS (it's
 * httpOnly) — the bearer token is still minted fresh, server-side, per outbound API call (see
 * `api-client.ts`). Swapping this dev stand-in for the real OIDC BFF later is a change confined to
 * this file and `dev-auth.ts`; nothing in the UI reads the cookie.
 *
 * Storing the identity itself (not just a lookup key into a fixed persona list) is what lets this
 * same session mechanism serve both the seeded demo accounts and real self-service signups: a
 * freshly-registered user isn't in any fixed list to look up by id.
 */
import { cookies } from "next/headers";

import type { DevPersona } from "@/server/dev-auth";
import type { AuthIdentity } from "@/lib/types";

const SESSION_COOKIE = "auditmind_session";
/** The API refresh token for the current session — httpOnly, never readable by client JS.
 * The BFF presents it to `POST /v1/auth/refresh` to rotate the session. */
const REFRESH_COOKIE = "auditmind_refresh";
/** The server-side SSO challenge id for the OIDC flow in progress (10 minutes, the same
 * lifetime as the API's challenge row). */
const SSO_COOKIE = "auditmind_sso";

export async function getSessionPersona(): Promise<DevPersona | null> {
  const store = await cookies();
  const value = store.get(SESSION_COOKIE)?.value;
  if (!value) return null;
  try {
    const parsed = JSON.parse(value) as Partial<DevPersona>;
    if (!parsed.subject || !parsed.displayName || !Array.isArray(parsed.tokenRoles)) return null;
    return parsed as DevPersona;
  } catch {
    return null;
  }
}

export async function setSessionPersona(persona: DevPersona): Promise<void> {
  const store = await cookies();
  store.set(SESSION_COOKIE, JSON.stringify(persona), {
    httpOnly: true,
    sameSite: "lax",
    secure: process.env.NODE_ENV === "production",
    path: "/",
    maxAge: 60 * 60 * 8,
  });
}

export async function clearSession(): Promise<void> {
  const store = await cookies();
  store.delete(SESSION_COOKIE);
  store.delete(REFRESH_COOKIE);
}

/**
 * Turns a completed API sign-in (password, passkey, MFA completion, or SSO callback) into the
 * BFF session: the persona cookie the UI reads, plus the refresh token the BFF rotates later.
 * The refresh token is stored httpOnly and never returned to the browser.
 */
export async function setSessionFromIdentity(identity: AuthIdentity): Promise<void> {
  await setSessionPersona({
    id: identity.subject,
    label: identity.display_name,
    subject: identity.subject,
    displayName: identity.display_name,
    tokenRoles: identity.role ? [identity.role] : [],
    note: identity.role ? `${identity.role} — ${identity.email}` : identity.email,
  });
  if (identity.refresh_token) {
    const store = await cookies();
    store.set(REFRESH_COOKIE, identity.refresh_token, {
      httpOnly: true,
      sameSite: "lax",
      secure: process.env.NODE_ENV === "production",
      path: "/",
      maxAge: 60 * 60 * 24 * 30,
    });
  }
}

export async function getRefreshToken(): Promise<string | null> {
  const store = await cookies();
  return store.get(REFRESH_COOKIE)?.value ?? null;
}

export async function clearRefreshToken(): Promise<void> {
  const store = await cookies();
  store.delete(REFRESH_COOKIE);
}

export async function setSsoChallenge(challengeId: string, provider: string): Promise<void> {
  const store = await cookies();
  store.set(SSO_COOKIE, JSON.stringify({ challenge_id: challengeId, provider }), {
    httpOnly: true,
    sameSite: "lax",
    secure: process.env.NODE_ENV === "production",
    path: "/",
    maxAge: 60 * 10,
  });
}

export async function getSsoChallenge(): Promise<{
  challenge_id: string;
  provider: string;
} | null> {
  const store = await cookies();
  const value = store.get(SSO_COOKIE)?.value;
  if (!value) return null;
  try {
    const parsed = JSON.parse(value) as { challenge_id?: unknown; provider?: unknown };
    if (typeof parsed.challenge_id !== "string" || typeof parsed.provider !== "string") {
      return null;
    }
    return { challenge_id: parsed.challenge_id, provider: parsed.provider };
  } catch {
    return null;
  }
}

export async function clearSsoChallenge(): Promise<void> {
  const store = await cookies();
  store.delete(SSO_COOKIE);
}
