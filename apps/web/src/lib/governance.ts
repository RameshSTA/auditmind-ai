/**
 * Pure helpers for the Governance panel (Phase 5).
 *
 * `daysSince` powers the access-review staleness flag (a grant older than
 * `STALE_AFTER_DAYS` is "due for review" — a prompt to certify or remove,
 * not an automatic revocation). `auditEventsQuery` builds the query string
 * for the audit-trail browser's filters.
 */

/** A membership grant older than this many days is flagged "due for review". */
export const STALE_AFTER_DAYS = 180;

export function daysSince(isoDate: string, now: Date = new Date()): number {
  const granted = new Date(isoDate).getTime();
  if (Number.isNaN(granted)) return 0;
  return Math.max(0, Math.floor((now.getTime() - granted) / 86_400_000));
}

export interface AuditEventFilters {
  action?: string;
  actorId?: string;
  subjectType?: string;
  limit?: number;
}

/** Governance tabs, in render order. The sign-off queue is deep-linkable
 * (`/workspace/governance?tab=signoff`) so the workspace home's "Review the
 * sign-off queue" card lands on the queue itself, not on the audit trail. */
export const GOVERNANCE_TABS = [
  "audit",
  "signoff",
  "reports",
  "reviews",
  "members",
  "killswitch",
] as const;

export type GovernanceTab = (typeof GOVERNANCE_TABS)[number];

/** Parses the `?tab=` deep link. Unknown or missing values fall back to the
 * audit trail — a bad link degrades to the first tab, never a blank panel. */
export function parseGovernanceTab(value: string | null | undefined): GovernanceTab {
  if (value && (GOVERNANCE_TABS as readonly string[]).includes(value)) {
    return value as GovernanceTab;
  }
  return "audit";
}

export function auditEventsQuery(filters: AuditEventFilters): string {
  const params = new URLSearchParams();
  if (filters.action?.trim()) params.set("action", filters.action.trim());
  if (filters.actorId?.trim()) params.set("actor_id", filters.actorId.trim());
  if (filters.subjectType?.trim()) params.set("subject_type", filters.subjectType.trim());
  if (filters.limit !== undefined) params.set("limit", String(filters.limit));
  const query = params.toString();
  return query ? `?${query}` : "";
}
