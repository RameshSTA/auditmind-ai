/**
 * Production auth path: the signed session cookie, BFF-minted access tokens, the JWKS the API
 * trusts, and the fail-closed startup guard.
 */
import { generateKeyPairSync } from "node:crypto";

import { SignJWT, createLocalJWKSet, jwtVerify } from "jose";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const jar = new Map<string, string>();
vi.mock("next/headers", () => ({
  cookies: async () => ({
    get: (name: string) => (jar.has(name) ? { name, value: jar.get(name)! } : undefined),
    set: (name: string, value: string) => void jar.set(name, value),
    delete: (name: string) => void jar.delete(name),
  }),
}));

import {
  assertProductionAuthConfigured,
  getPublicJwks,
  mintAccessToken,
  readBffTokenConfig,
} from "../src/server/access-token";
import type { DevPersona } from "../src/server/dev-auth";
import { getSessionPersona, setSessionPersona } from "../src/server/session";

const PERSONA: DevPersona = {
  id: "u1",
  label: "Real User",
  subject: "user-123",
  displayName: "Real User",
  tokenRoles: ["Auditor"],
  note: "Auditor",
};

function rsaPem(): string {
  return generateKeyPairSync("rsa", { modulusLength: 2048 })
    .privateKey.export({ type: "pkcs8", format: "pem" })
    .toString();
}

const ENV_KEYS = [
  "NODE_ENV",
  "AUDITMIND_DEV_AUTH",
  "AUDITMIND_SESSION_SECRET",
  "AUDITMIND_BFF_SIGNING_KEY",
  "AUDITMIND_BFF_ISSUER",
  "AUDITMIND_BFF_AUDIENCE",
] as const;

beforeEach(() => {
  jar.clear();
  for (const k of ENV_KEYS) vi.stubEnv(k, "");
  vi.stubEnv("AUDITMIND_DEV_AUTH", "");
});
afterEach(() => vi.unstubAllEnvs());

describe("signed session cookie", () => {
  it("round-trips an identity", async () => {
    await setSessionPersona(PERSONA);
    expect(await getSessionPersona()).toMatchObject({ subject: "user-123", tokenRoles: ["Auditor"] });
  });

  it("the stored cookie is a signed token, not readable JSON identity", async () => {
    await setSessionPersona(PERSONA);
    const raw = jar.get("auditmind_session")!;
    expect(raw.split(".")).toHaveLength(3);
    expect(raw.startsWith("{")).toBe(false);
  });

  it("rejects a hand-written plain-JSON cookie (the old, forgeable format)", async () => {
    jar.set(
      "auditmind_session",
      JSON.stringify({ subject: "victim", displayName: "x", tokenRoles: ["CAE"] }),
    );
    expect(await getSessionPersona()).toBeNull();
  });

  it("rejects a cookie signed with a different secret", async () => {
    const forged = await new SignJWT({ persona: { ...PERSONA, tokenRoles: ["CAE"] } })
      .setProtectedHeader({ alg: "HS256" })
      .setIssuer("auditmind-bff-session")
      .setExpirationTime("1h")
      .sign(new TextEncoder().encode("attacker-chosen-secret-attacker-chosen-secret"));
    jar.set("auditmind_session", forged);
    expect(await getSessionPersona()).toBeNull();
  });

  it("rejects a cookie whose payload was edited after signing", async () => {
    await setSessionPersona(PERSONA);
    const [h, , sig] = jar.get("auditmind_session")!.split(".");
    const evil = Buffer.from(
      JSON.stringify({ persona: { ...PERSONA, subject: "admin", tokenRoles: ["CAE"] }, iss: "auditmind-bff-session" }),
    ).toString("base64url");
    jar.set("auditmind_session", `${h}.${evil}.${sig}`);
    expect(await getSessionPersona()).toBeNull();
  });

  it("rejects an unsigned alg=none token", async () => {
    const b64 = (o: object) => Buffer.from(JSON.stringify(o)).toString("base64url");
    jar.set(
      "auditmind_session",
      `${b64({ alg: "none" })}.${b64({ persona: PERSONA, iss: "auditmind-bff-session" })}.`,
    );
    expect(await getSessionPersona()).toBeNull();
  });

  it("refuses to use the dev secret in production", async () => {
    vi.stubEnv("NODE_ENV", "production");
    await expect(setSessionPersona(PERSONA)).rejects.toThrow(/AUDITMIND_SESSION_SECRET/);
  });
});

describe("production access tokens", () => {
  it("are signed with the BFF key and verifiable against the published JWKS", async () => {
    vi.stubEnv("AUDITMIND_BFF_SIGNING_KEY", rsaPem());
    vi.stubEnv("AUDITMIND_BFF_AUDIENCE", "my-api");
    vi.stubEnv("AUDITMIND_BFF_ISSUER", "my-bff");

    const token = await mintAccessToken(PERSONA);
    const jwks = await getPublicJwks();
    expect(jwks?.keys).toHaveLength(1);
    // The API-side check: signature + issuer + audience + expiry, via the public key set only.
    const { payload } = await jwtVerify(token, createLocalJWKSet(jwks!), {
      issuer: "my-bff",
      audience: "my-api",
    });
    expect(payload.sub).toBe("user-123");
    expect(payload.roles).toEqual(["Auditor"]);
    expect(payload.exp! - payload.iat!).toBeLessThanOrEqual(600);
  });

  it("never publish private key material", async () => {
    vi.stubEnv("AUDITMIND_BFF_SIGNING_KEY", rsaPem());
    const key = ((await getPublicJwks())!.keys[0] ?? {}) as unknown as Record<string, unknown>;
    for (const secretField of ["d", "p", "q", "dp", "dq", "qi"]) {
      expect(key[secretField]).toBeUndefined();
    }
    expect(key).toMatchObject({ kty: "RSA", alg: "RS256", use: "sig" });
    expect(typeof key.kid).toBe("string");
  });

  it("accept a PEM supplied with literal \\n sequences (as env files / secret stores deliver it)", async () => {
    vi.stubEnv("AUDITMIND_BFF_SIGNING_KEY", rsaPem().replace(/\n/g, "\\n"));
    const token = await mintAccessToken(PERSONA);
    expect(token.split(".")).toHaveLength(3);
  });

  it("refuse to mint with no key configured", async () => {
    await expect(mintAccessToken(PERSONA)).rejects.toThrow(/AUDITMIND_BFF_SIGNING_KEY/);
    expect(await getPublicJwks()).toBeNull();
    expect(readBffTokenConfig({} as NodeJS.ProcessEnv)).toBeNull();
  });
});

describe("production startup guard", () => {
  const good = () => ({
    NODE_ENV: "production",
    AUDITMIND_SESSION_SECRET: "x".repeat(40),
    AUDITMIND_BFF_SIGNING_KEY: rsaPem(),
  });

  it("passes with a strong secret and a valid key", async () => {
    await expect(assertProductionAuthConfigured(good() as NodeJS.ProcessEnv)).resolves.toBeUndefined();
  });

  it("fails without a session secret, or with a short one", async () => {
    await expect(
      assertProductionAuthConfigured({ ...good(), AUDITMIND_SESSION_SECRET: "" } as NodeJS.ProcessEnv),
    ).rejects.toThrow(/SESSION_SECRET/);
    await expect(
      assertProductionAuthConfigured({ ...good(), AUDITMIND_SESSION_SECRET: "short" } as NodeJS.ProcessEnv),
    ).rejects.toThrow(/SESSION_SECRET/);
  });

  it("fails without a signing key, or with garbage in its place", async () => {
    await expect(
      assertProductionAuthConfigured({ ...good(), AUDITMIND_BFF_SIGNING_KEY: "" } as NodeJS.ProcessEnv),
    ).rejects.toThrow(/BFF_SIGNING_KEY/);
    await expect(
      assertProductionAuthConfigured({ ...good(), AUDITMIND_BFF_SIGNING_KEY: "not a key" } as NodeJS.ProcessEnv),
    ).rejects.toThrow(/not a valid/);
  });

  it("does nothing outside production", async () => {
    await expect(assertProductionAuthConfigured({ NODE_ENV: "development" } as NodeJS.ProcessEnv)).resolves.toBeUndefined();
  });
});
