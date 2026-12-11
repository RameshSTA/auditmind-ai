/**
 * WebAuthn browser helpers — base64url conversion and the `navigator.credentials` calls for
 * passkey registration and sign-in.
 *
 * The wire format is base64url (no padding) throughout: the API's options carry challenges and
 * credential ids as base64url strings, and the browser's `ArrayBuffer` responses go back the
 * same way. These helpers are pure (no DOM access except the guarded `isWebAuthnAvailable`
 * check) so they are unit-testable in vitest.
 */

export function base64urlEncode(data: ArrayBuffer | Uint8Array): string {
  const bytes = data instanceof Uint8Array ? data : new Uint8Array(data);
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

export function base64urlDecode(value: string): Uint8Array<ArrayBuffer> {
  const normalized = value.replace(/-/g, "+").replace(/_/g, "/");
  const padded = normalized + "=".repeat((4 - (normalized.length % 4)) % 4);
  const binary = atob(padded);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  return bytes;
}

export function isWebAuthnAvailable(): boolean {
  return (
    typeof window !== "undefined" &&
    typeof window.PublicKeyCredential !== "undefined" &&
    typeof navigator !== "undefined" &&
    typeof navigator.credentials?.create === "function"
  );
}

/** The `publicKey` options the API returns, with base64url fields decoded for the browser. */
export interface PasskeyCreationOptions {
  challenge_id: string;
  options: {
    rp: { name: string; id: string };
    user: { id: string; name: string; displayName: string };
    challenge: string;
    pubKeyCredParams: Array<{ type: string; alg: number }>;
    timeout?: number;
    attestation?: string;
    authenticatorSelection?: Record<string, unknown>;
    excludeCredentials?: Array<{ type: string; id: string }>;
  };
}

export interface PasskeyRequestOptions {
  challenge_id: string;
  options: {
    challenge: string;
    timeout?: number;
    rpId?: string;
    allowCredentials?: Array<{ type: string; id: string; transports?: string[] }>;
    userVerification?: string;
  };
}

export function toCreationOptions(input: PasskeyCreationOptions): PublicKeyCredentialCreationOptions {
  const { options } = input;
  return {
    rp: options.rp,
    user: {
      id: base64urlDecode(options.user.id),
      name: options.user.name,
      displayName: options.user.displayName,
    },
    challenge: base64urlDecode(options.challenge),
    pubKeyCredParams: options.pubKeyCredParams as PublicKeyCredentialParameters[],
    timeout: options.timeout,
    attestation: (options.attestation ?? "none") as AttestationConveyancePreference,
    authenticatorSelection: options.authenticatorSelection as AuthenticatorSelectionCriteria | undefined,
    excludeCredentials: (options.excludeCredentials ?? []).map((c) => ({
      type: "public-key" as const,
      id: base64urlDecode(c.id),
    })),
  };
}

export function toRequestOptions(input: PasskeyRequestOptions): PublicKeyCredentialRequestOptions {
  const { options } = input;
  return {
    challenge: base64urlDecode(options.challenge),
    timeout: options.timeout,
    rpId: options.rpId,
    allowCredentials: (options.allowCredentials ?? []).map((c) => ({
      type: "public-key" as const,
      id: base64urlDecode(c.id),
      transports: c.transports as AuthenticatorTransport[] | undefined,
    })),
    userVerification: (options.userVerification ?? "preferred") as UserVerificationRequirement,
  };
}

/** Serializes a `navigator.credentials.create()` result for the API's finish call. */
export function serializeRegistrationCredential(
  credential: PublicKeyCredential,
): Record<string, unknown> {
  const response = credential.response as AuthenticatorAttestationResponse;
  return {
    credential_id: base64urlEncode(credential.rawId),
    client_data_json: base64urlEncode(response.clientDataJSON),
    attestation_object: base64urlEncode(response.attestationObject),
    transports: typeof response.getTransports === "function" ? response.getTransports() : [],
  };
}

/** Serializes a `navigator.credentials.get()` result for the API's finish call. */
export function serializeAssertionCredential(
  credential: PublicKeyCredential,
): Record<string, unknown> {
  const response = credential.response as AuthenticatorAssertionResponse;
  return {
    credential_id: base64urlEncode(credential.rawId),
    client_data_json: base64urlEncode(response.clientDataJSON),
    authenticator_data: base64urlEncode(response.authenticatorData),
    signature: base64urlEncode(response.signature),
    user_handle: response.userHandle ? base64urlEncode(response.userHandle) : null,
  };
}
