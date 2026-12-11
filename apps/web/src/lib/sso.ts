/**
 * SSO button gating — pure helpers so the rule "a provider's button is enabled only when the
 * deployment reports it configured" is testable without rendering the login form.
 *
 * States: providers not loaded yet (`null`) → buttons disabled, no note (the fetch is in
 * flight); loaded with nothing configured → buttons disabled *with* the note; loaded with a
 * provider configured → that provider's button is a working link, the note is hidden.
 */
import type { SsoProviderStatus } from "@/lib/types";

export function ssoProviderConfigured(
  providers: SsoProviderStatus[] | null,
  name: string,
): boolean {
  return providers?.some((p) => p.provider === name && p.configured) ?? false;
}

export function ssoNoteVisible(providers: SsoProviderStatus[] | null): boolean {
  return providers !== null && !providers.some((p) => p.configured);
}
