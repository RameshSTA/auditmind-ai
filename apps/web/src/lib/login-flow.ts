/**
 * Pure helpers for the entry flow: the AuditMind two-step login, the
 * "land straight in the workspace" redirect, and the workspace-home greeting.
 *
 * Pure on purpose — every rule here is unit-tested in tests/entry-flow.test.tsx
 * without rendering anything, so a change to the flow cannot silently change
 * what a user lands on after signing in.
 */
import type { Membership } from "@/lib/types";

/** Minimal, honest email check for the login first step: one "@", text on both
 * sides, and a dot in the domain. This is a UX gate only — the API still
 * verifies the address against real credentials on the password step. */
export function isValidEmailAddress(email: string): boolean {
  const trimmed = email.trim();
  if (trimmed.length === 0 || trimmed.length > 254) return false;
  if (/\s/.test(trimmed)) return false;
  const parts = trimmed.split("@");
  if (parts.length !== 2) return false;
  const [local, domain] = parts as [string, string];
  if (!local || !domain) return false;
  if (!domain.includes(".")) return false;
  if (domain.startsWith(".") || domain.endsWith(".")) return false;
  return true;
}

/**
 * Where a signed-in user lands from /engagements: straight into their first
 * workspace — no list page in the way (the engagement switcher in the top bar
 * covers several engagements). With no engagements there is nothing to open,
 * so no redirect: returns null and the caller renders the empty state.
 */
export function resolveEngagementsLanding(
  memberships: readonly Membership[] | null,
): { engagementId: string } | null {
  const first = memberships?.[0];
  return first ? { engagementId: first.engagement_id } : null;
}

/** First name for the "Welcome back, Ramesh" greeting — first token of the
 * display name, falling back to the whole name when there is only one. */
export function firstName(displayName: string): string {
  const first = displayName.trim().split(/\s+/)[0];
  return first ? first : displayName;
}

/** AuditMind home date: "Dec 3, 2026". Pure and locale-pinned so the
 * greeting never renders a different date shape per machine. */
export function formatWelcomeDate(date: Date = new Date()): string {
  return date.toLocaleDateString("en-US", {
    month: "short",
    day: "numeric",
    year: "numeric",
  });
}
