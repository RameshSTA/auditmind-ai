/**
 * Auth-wave tests: the SSO button gating rule and the WebAuthn base64url helpers the passkey
 * flows depend on. Pure functions only — the browser ceremony itself needs a real authenticator
 * and is covered live (see docs/engineering/PHASE1_AUTH.md).
 */
import { describe, expect, it } from "vitest";

import { ssoNoteVisible, ssoProviderConfigured } from "../src/lib/sso";
import type { SsoProviderStatus } from "../src/lib/types";
import {
  base64urlDecode,
  base64urlEncode,
  toCreationOptions,
  toRequestOptions,
} from "../src/lib/webauthn";

const NONE_CONFIGURED: SsoProviderStatus[] = [
  { provider: "google", configured: false },
  { provider: "microsoft", configured: false },
];

const GOOGLE_ONLY: SsoProviderStatus[] = [
  { provider: "google", configured: true },
  { provider: "microsoft", configured: false },
];

describe("ssoProviderConfigured / ssoNoteVisible", () => {
  it("disables every button and shows the note when nothing is configured", () => {
    expect(ssoProviderConfigured(NONE_CONFIGURED, "google")).toBe(false);
    expect(ssoProviderConfigured(NONE_CONFIGURED, "microsoft")).toBe(false);
    expect(ssoNoteVisible(NONE_CONFIGURED)).toBe(true);
  });

  it("enables only the configured provider and hides the note", () => {
    expect(ssoProviderConfigured(GOOGLE_ONLY, "google")).toBe(true);
    expect(ssoProviderConfigured(GOOGLE_ONLY, "microsoft")).toBe(false);
    expect(ssoNoteVisible(GOOGLE_ONLY)).toBe(false);
  });

  it("shows no note while providers are still loading (null)", () => {
    expect(ssoProviderConfigured(null, "google")).toBe(false);
    expect(ssoNoteVisible(null)).toBe(false);
  });
});

describe("base64url helpers", () => {
  it("round-trips arbitrary bytes without padding", () => {
    const bytes = new Uint8Array([0, 1, 2, 250, 251, 252, 253, 254, 255]);
    const encoded = base64urlEncode(bytes);
    expect(encoded).not.toContain("+");
    expect(encoded).not.toContain("/");
    expect(encoded).not.toContain("=");
    expect(Array.from(base64urlDecode(encoded))).toEqual(Array.from(bytes));
  });

  it("decodes a known WebAuthn challenge", () => {
    // "test-challenge-32-bytes-long!!" as base64url.
    const decoded = base64urlDecode("dGVzdC1jaGFsbGVuZ2UtMzItYnl0ZXMtbG9uZyEh");
    expect(new TextDecoder().decode(decoded)).toBe("test-challenge-32-bytes-long!!");
  });
});

describe("toCreationOptions / toRequestOptions", () => {
  it("decodes the challenge, user id, and excluded credentials", () => {
    const options = toCreationOptions({
      challenge_id: "challenge-1",
      options: {
        rp: { name: "auditmind", id: "localhost" },
        user: { id: "dXNlci0x", name: "jane@example.com", displayName: "Jane Doe" },
        challenge: "Y2hhbGxlbmdl",
        pubKeyCredParams: [{ type: "public-key", alg: -7 }],
        timeout: 60000,
        attestation: "none",
        excludeCredentials: [{ type: "public-key", id: "Y3JlZC0x" }],
      },
    });
    expect(options.rp.id).toBe("localhost");
    expect(new TextDecoder().decode(options.user.id)).toBe("user-1");
    expect(new TextDecoder().decode(options.challenge)).toBe("challenge");
    expect(options.excludeCredentials).toHaveLength(1);
    expect(new TextDecoder().decode(options.excludeCredentials?.[0]?.id ?? new Uint8Array())).toBe(
      "cred-1",
    );
  });

  it("decodes request options with allowCredentials", () => {
    const options = toRequestOptions({
      challenge_id: "challenge-2",
      options: {
        challenge: "Y2hhbGxlbmdl",
        rpId: "localhost",
        allowCredentials: [{ type: "public-key", id: "Y3JlZC0x", transports: ["internal"] }],
        userVerification: "preferred",
      },
    });
    expect(options.rpId).toBe("localhost");
    expect(options.allowCredentials).toHaveLength(1);
    expect(new TextDecoder().decode(options.allowCredentials?.[0]?.id ?? new Uint8Array())).toBe(
      "cred-1",
    );
  });
});
