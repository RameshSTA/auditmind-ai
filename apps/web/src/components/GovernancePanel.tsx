"use client";

/**
 * Governance section — the audit-trail browser, sign-off queue, report
 * approvals, access reviews, and engagement-membership management (Phase 5).
 *
 * Every tab is a real surface over a real endpoint; the gates are enforced in
 * the API, not here — the UI shows the button and surfaces the API's
 * decision (a 403 for the wrong role, a 400 for a four-eyes violation), so
 * the rule lives in exactly one place.
 *
 * * Audit trail — the append-only event history, newest first, with exact-match
 *   filters. There is no edit or delete: the trail only ever grows.
 * * Sign-off queue — draft findings awaiting the mandatory human confirm /
 *   reject. Rejecting needs a documented reason.
 * * Report approvals — generated reports start as drafts; approval is a
 *   four-eyes act (never the author) and terminal.
 * * Access reviews — the roster with grant age; grants older than 180 days
 *   are flagged "due for review". Completing a review certifies the checked
 *   members still need access (one audit event each) — it changes nothing.
 * * Members — add an existing user by email, or remove a member.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import React, { useState } from "react";

import { ErrorNotice, SkeletonCards } from "@/components/ui";
import { useToast } from "@/components/Toast";
import { bffDelete, bffGet, bffPost, bffPut } from "@/lib/client-api";
import {
  GOVERNANCE_TABS,
  STALE_AFTER_DAYS,
  auditEventsQuery,
  daysSince,
  type GovernanceTab,
} from "@/lib/governance";
import { visibleWindow } from "@/lib/virtualization";
import type {
  AuditEvent,
  ChainVerification,
  EngagementRosterEntry,
  Finding,
  KillSwitchState,
  Report,
  RetentionSetting,
} from "@/lib/types";

const TABS: { key: GovernanceTab; label: string }[] = GOVERNANCE_TABS.map((key) => ({
  key,
  label:
    key === "audit"
      ? "Audit trail"
      : key === "signoff"
        ? "Sign-off queue"
        : key === "reports"
          ? "Report approvals"
          : key === "reviews"
            ? "Access reviews"
            : key === "members"
              ? "Members"
              : "Kill-switch",
}));

const MEMBER_ROLES = ["auditor", "fraud_analyst", "compliance_manager", "cae"] as const;

/**
 * `initialTab` is the `?tab=` deep link (parsed by the section page with
 * `parseGovernanceTab`) — it only sets the first tab; clicking tabs afterwards
 * works exactly as before.
 */
export function GovernancePanel({
  engagementId,
  initialTab = "audit",
}: {
  engagementId: string;
  initialTab?: GovernanceTab;
}) {
  const [tab, setTab] = useState<GovernanceTab>(initialTab);
  return (
    <div className="panel-stack">
      <div role="tablist" aria-label="Governance surfaces">
        {TABS.map((t) => (
          <button
            key={t.key}
            type="button"
            role="tab"
            aria-selected={tab === t.key}
            onClick={() => setTab(t.key)}
          >
            {t.label}
          </button>
        ))}
      </div>
      {tab === "audit" && <AuditTrailTab engagementId={engagementId} />}
      {tab === "signoff" && <SignOffTab engagementId={engagementId} />}
      {tab === "reports" && <ReportApprovalsTab engagementId={engagementId} />}
      {tab === "reviews" && <AccessReviewsTab engagementId={engagementId} />}
      {tab === "members" && <MembersTab engagementId={engagementId} />}
      {tab === "killswitch" && <KillSwitchTab />}
    </div>
  );
}

/* ------------------------------------------------------------- audit trail */

function AuditTrailTab({ engagementId }: { engagementId: string }) {
  const [action, setAction] = useState("");
  const [actorId, setActorId] = useState("");
  const [subjectType, setSubjectType] = useState("");
  const [applied, setApplied] = useState({ action: "", actorId: "", subjectType: "" });
  // Windowing (Phase 6): the trail can hold 1,000 rows; rendering them all
  // as DOM nodes makes the page sluggish, so only the visible window (plus
  // overscan) is rendered, with spacer rows holding the scroll height.
  // Rows are single-line cells (see `.table-scroll` in globals.css), so the
  // fixed 45px height in `AUDIT_ROW_HEIGHT_PX` is exact, not an estimate.
  const [scrollTop, setScrollTop] = useState(0);
  const AUDIT_VIEWPORT_HEIGHT_PX = 480;
  const AUDIT_ROW_HEIGHT_PX = 45;

  const eventsQuery = useQuery({
    queryKey: ["audit-events", engagementId, applied],
    queryFn: () =>
      bffGet<AuditEvent[]>(
        `/api/bff/engagements/${engagementId}/audit-events${auditEventsQuery({
          action: applied.action,
          actorId: applied.actorId,
          subjectType: applied.subjectType,
          limit: 200,
        })}`,
      ),
  });

  return (
    <div className="panel-stack">
      <p className="muted">
        The append-only audit trail, newest first. Filters are exact matches.
        Nothing here can be edited or deleted — the trail only ever grows. Every entry is
        hash-chained to the one before it; verify the chain below.
      </p>
      <ChainVerificationSection engagementId={engagementId} />
      <RetentionSection engagementId={engagementId} />
      <form
        className="panel-stack"
        onSubmit={(e) => {
          e.preventDefault();
          setApplied({ action, actorId, subjectType });
        }}
      >
        <label>
          Action (e.g. reporting.report_approved)
          <input value={action} onChange={(e) => setAction(e.target.value)} />
        </label>
        <label>
          Actor id
          <input value={actorId} onChange={(e) => setActorId(e.target.value)} />
        </label>
        <label>
          Subject type (e.g. finding, report, engagement_member)
          <input value={subjectType} onChange={(e) => setSubjectType(e.target.value)} />
        </label>
        <div>
          <button type="submit">Apply filters</button>{" "}
          <button
            type="button"
            onClick={() => {
              setAction("");
              setActorId("");
              setSubjectType("");
              setApplied({ action: "", actorId: "", subjectType: "" });
            }}
          >
            Clear
          </button>
        </div>
      </form>
      {eventsQuery.isPending && <SkeletonCards />}
      {eventsQuery.isError && <ErrorNotice error={eventsQuery.error} />}
      {eventsQuery.data !== undefined &&
        (() => {
          const events = eventsQuery.data;
          const win = visibleWindow({
            total: events.length,
            scrollTop,
            rowHeight: AUDIT_ROW_HEIGHT_PX,
            viewportHeight: AUDIT_VIEWPORT_HEIGHT_PX,
          });
          const visible = events.slice(win.start, win.end);
          return (
            <div>
              <div
                className="table-scroll"
                onScroll={(e) => setScrollTop(e.currentTarget.scrollTop)}
              >
                <table className="data">
                  <thead>
                    <tr>
                      <th>When</th>
                      <th>Actor</th>
                      <th>Action</th>
                      <th>Subject</th>
                    </tr>
                  </thead>
                  <tbody>
                    {win.topSpacer > 0 && (
                      <tr aria-hidden="true">
                        <td
                          colSpan={4}
                          style={{ height: win.topSpacer, padding: 0, border: 0 }}
                        />
                      </tr>
                    )}
                    {visible.map((event) => (
                      <tr key={event.id}>
                        <td>{event.occurred_at}</td>
                        <td>
                          {event.actor_type}:{event.actor_id.slice(0, 8)}
                        </td>
                        <td>{event.action}</td>
                        <td>
                          {event.subject_type}:{event.subject_id.slice(0, 8)}
                        </td>
                      </tr>
                    ))}
                    {win.bottomSpacer > 0 && (
                      <tr aria-hidden="true">
                        <td
                          colSpan={4}
                          style={{ height: win.bottomSpacer, padding: 0, border: 0 }}
                        />
                      </tr>
                    )}
                    {events.length === 0 && (
                      <tr>
                        <td colSpan={4}>No events match these filters.</td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
              {events.length > 0 && (
                <p className="muted">
                  Showing rows {win.start + 1}–{win.end} of {events.length}.
                </p>
              )}
            </div>
          );
        })()}
    </div>
  );
}

/* ----------------------------------------------------------- sign-off queue */

/**
 * Hash-chain verification — re-computes the engagement's audit-trail chain, oldest first.
 * A broken chain names the first failing entry and why; legacy rows written before chaining
 * existed are counted separately, never as broken.
 */
function ChainVerificationSection({ engagementId }: { engagementId: string }) {
  const { data, isLoading, error, refetch, isFetching } = useQuery({
    queryKey: ["audit-trail-verify", engagementId],
    queryFn: () =>
      bffGet<ChainVerification>(`/api/bff/engagements/${engagementId}/audit-trail/verify`),
  });

  return (
    <div className="card">
      <div className="flex items-center gap-3">
        <strong>Hash-chain verification</strong>
        <button className="btn" onClick={() => void refetch()} disabled={isFetching}>
          {isFetching ? "Verifying…" : "Verify chain"}
        </button>
      </div>
      {isLoading ? <p className="muted mt-2">Loading verification…</p> : null}
      {error ? (
        <div className="mt-2">
          <ErrorNotice error={error} />
        </div>
      ) : null}
      {data ? (
        <p className="mt-2 text-[13px]">
          {data.intact ? (
            <span className="text-risk-low">
              Chain intact — {data.checked} hashed entr{data.checked === 1 ? "y" : "ies"} verified.
            </span>
          ) : (
            <span className="text-risk-critical">
              Chain broken at event {data.first_broken_event_id} — {data.first_broken_reason}
            </span>
          )}
          {data.legacy_unhashed > 0 ? (
            <span className="muted">
              {" "}
              · {data.legacy_unhashed} legacy unhashed entr{data.legacy_unhashed === 1 ? "y" : "ies"}{" "}
              (written before chaining existed).
            </span>
          ) : null}
          {data.retention_truncated > 0 ? (
            <span className="muted">
              {" "}
              · {data.retention_truncated} retention truncation
              {data.retention_truncated === 1 ? "" : "s"} (expired history deleted by the
              retention job, each documented by a marker event).
            </span>
          ) : null}
        </p>
      ) : null}
    </div>
  );
}

/**
 * Retention setting — the engagement's audit-trail retention period, default 7 years,
 * configurable 1–10 years (Compliance Manager / CAE only; the API enforces the role). The
 * setting is persisted; it does not itself delete anything — no retention enforcement job
 * exists yet.
 */
function RetentionSection({ engagementId }: { engagementId: string }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const { data, isLoading, error } = useQuery({
    queryKey: ["audit-trail-retention", engagementId],
    queryFn: () =>
      bffGet<RetentionSetting>(`/api/bff/engagements/${engagementId}/audit-trail/retention`),
  });
  const [years, setYears] = useState(7);
  const [hydrated, setHydrated] = useState(false);
  const save = useMutation({
    mutationFn: () =>
      bffPut<RetentionSetting>(`/api/bff/engagements/${engagementId}/audit-trail/retention`, {
        retain_years: years,
      }),
    onSuccess: (setting) => {
      toast.show(`Retention set to ${setting.retain_years} years.`);
      void queryClient.invalidateQueries({ queryKey: ["audit-trail-retention", engagementId] });
    },
  });

  if (data && !hydrated) {
    setYears(data.retain_years);
    setHydrated(true);
  }

  return (
    <div className="card">
      <strong>Retention</strong>
      {isLoading ? <p className="muted mt-2">Loading retention…</p> : null}
      {error ? (
        <div className="mt-2">
          <ErrorNotice error={error} />
        </div>
      ) : null}
      {data ? (
        <div className="mt-2 flex flex-wrap items-center gap-2.5">
          <label className="text-[13px]">
            Retain the audit trail for{" "}
            <input
              type="number"
              className="input w-20"
              min={1}
              max={10}
              value={years}
              onChange={(event) => setYears(Number(event.target.value))}
              aria-label="Retention years"
            />{" "}
            years
          </label>
          <button className="btn" onClick={() => save.mutate()} disabled={save.isPending}>
            {save.isPending ? "Saving…" : "Save retention"}
          </button>
          <span className="muted text-[13px]">
            {data.is_default
              ? "Currently the 7-year default (no setting saved yet)."
              : `Currently ${data.retain_years} years (set by ${data.updated_by ?? "—"}${data.updated_at ? ` · ${new Date(data.updated_at).toLocaleString("en-AU", { dateStyle: "medium", timeStyle: "short" })}` : ""}).`}
          </span>
        </div>
      ) : null}
      {save.error ? (
        <div className="mt-2">
          <ErrorNotice error={save.error} />
        </div>
      ) : null}
    </div>
  );
}

function SignOffTab({ engagementId }: { engagementId: string }) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [rejectReason, setRejectReason] = useState<Record<string, string>>({});

  const findingsQuery = useQuery({
    queryKey: ["findings", engagementId],
    queryFn: () => bffGet<Finding[]>(`/api/bff/engagements/${engagementId}/findings`),
  });

  const invalidate = () =>
    void queryClient.invalidateQueries({ queryKey: ["findings", engagementId] });
  const confirm = useMutation({
    mutationFn: (id: string) =>
      bffPost<Finding>(`/api/bff/engagements/${engagementId}/findings/${id}/confirm`, {}),
    onSuccess: () => {
      toast.show("Finding confirmed.");
      invalidate();
    },
  });
  const reject = useMutation({
    mutationFn: (body: { id: string; reason: string }) =>
      bffPost<Finding>(
        `/api/bff/engagements/${engagementId}/findings/${body.id}/reject`,
        { reason: body.reason },
      ),
    onSuccess: () => {
      toast.show("Finding rejected.");
      invalidate();
    },
  });

  const drafts = (findingsQuery.data ?? []).filter((f) => f.status === "draft");

  return (
    <div className="panel-stack">
      <p className="muted">
        Draft findings awaiting the mandatory human sign-off. Confirming makes
        a finding audit-ready; rejecting needs a documented reason.
      </p>
      {findingsQuery.isPending && <SkeletonCards />}
      {findingsQuery.isError && <ErrorNotice error={findingsQuery.error} />}
      {findingsQuery.data !== undefined &&
        (drafts.length === 0 ? (
          <p className="muted">Nothing awaiting sign-off — every finding is decided.</p>
        ) : (
          <table className="data">
            <thead>
              <tr>
                <th>Finding</th>
                <th>Severity</th>
                <th>Reject reason</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {drafts.map((finding) => (
                <tr key={finding.id}>
                  <td>{finding.title}</td>
                  <td>{finding.severity}</td>
                  <td>
                    <input
                      value={rejectReason[finding.id] ?? ""}
                      onChange={(e) =>
                        setRejectReason((prev) => ({
                          ...prev,
                          [finding.id]: e.target.value,
                        }))
                      }
                      placeholder="Reason (required to reject)"
                      aria-label={`Reject reason for ${finding.title}`}
                    />
                  </td>
                  <td>
                    <button
                      type="button"
                      disabled={confirm.isPending}
                      onClick={() => confirm.mutate(finding.id)}
                    >
                      Confirm
                    </button>{" "}
                    <button
                      type="button"
                      disabled={
                        reject.isPending || !(rejectReason[finding.id] ?? "").trim()
                      }
                      onClick={() =>
                        reject.mutate({
                          id: finding.id,
                          reason: (rejectReason[finding.id] ?? "").trim(),
                        })
                      }
                    >
                      Reject
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ))}
      {(confirm.isError || reject.isError) && (
        <ErrorNotice error={confirm.isError ? confirm.error : reject.error} />
      )}
    </div>
  );
}

/* -------------------------------------------------------- report approvals */

function ReportApprovalsTab({ engagementId }: { engagementId: string }) {
  const toast = useToast();
  const queryClient = useQueryClient();

  const reportsQuery = useQuery({
    queryKey: ["reports", engagementId],
    queryFn: () => bffGet<Report[]>(`/api/bff/engagements/${engagementId}/reports`),
  });

  const invalidate = () =>
    void queryClient.invalidateQueries({ queryKey: ["reports", engagementId] });
  const approve = useMutation({
    mutationFn: (id: string) =>
      bffPost<Report>(`/api/bff/engagements/${engagementId}/reports/${id}/approve`, {}),
    onSuccess: () => {
      toast.show("Report approved.");
      invalidate();
    },
  });
  const reject = useMutation({
    mutationFn: (id: string) =>
      bffPost<Report>(`/api/bff/engagements/${engagementId}/reports/${id}/reject`, {}),
    onSuccess: () => {
      toast.show("Report rejected.");
      invalidate();
    },
  });

  return (
    <div className="panel-stack">
      <p className="muted">
        Generated reports start as drafts. Approval is a four-eyes act — the
        report&apos;s author cannot approve it — and a decision is terminal:
        correcting it means generating a new report version.
      </p>
      {reportsQuery.isPending && <SkeletonCards />}
      {reportsQuery.isError && <ErrorNotice error={reportsQuery.error} />}
      {reportsQuery.data !== undefined && (
        <table className="data">
          <thead>
            <tr>
              <th>Version</th>
              <th>Generated</th>
              <th>Status</th>
              <th>Reviewed by</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {reportsQuery.data.map((report) => (
              <tr key={report.id}>
                <td>v{report.version}</td>
                <td>{report.generated_at}</td>
                <td>{report.status}</td>
                <td>{report.reviewed_by?.slice(0, 8) ?? "—"}</td>
                <td>
                  {report.status === "draft" && (
                    <>
                      <button
                        type="button"
                        disabled={approve.isPending}
                        onClick={() => approve.mutate(report.id)}
                      >
                        Approve
                      </button>{" "}
                      <button
                        type="button"
                        disabled={reject.isPending}
                        onClick={() => reject.mutate(report.id)}
                      >
                        Reject
                      </button>
                    </>
                  )}
                </td>
              </tr>
            ))}
            {reportsQuery.data.length === 0 && (
              <tr>
                <td colSpan={5}>No reports generated yet.</td>
              </tr>
            )}
          </tbody>
        </table>
      )}
      {(approve.isError || reject.isError) && (
        <ErrorNotice error={approve.isError ? approve.error : reject.error} />
      )}
    </div>
  );
}

/* ---------------------------------------------------------- access reviews */

function useRoster(engagementId: string) {
  return useQuery({
    queryKey: ["members", engagementId],
    queryFn: () =>
      bffGet<EngagementRosterEntry[]>(`/api/bff/engagements/${engagementId}/members`),
  });
}

function AccessReviewsTab({ engagementId }: { engagementId: string }) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [checked, setChecked] = useState<string[]>([]);
  const rosterQuery = useRoster(engagementId);

  const review = useMutation({
    mutationFn: (userIds: string[]) =>
      bffPost<{ reviewed_user_ids: string[] }>(
        `/api/bff/engagements/${engagementId}/members/access-review`,
        { user_ids: userIds },
      ),
    onSuccess: (result) => {
      toast.show(`Access reviewed for ${result.reviewed_user_ids.length} member(s).`);
      setChecked([]);
      void queryClient.invalidateQueries({ queryKey: ["members", engagementId] });
    },
  });

  return (
    <div className="panel-stack">
      <p className="muted">
        Certify that each member still needs access. A grant older than{" "}
        {STALE_AFTER_DAYS} days is flagged &ldquo;due for review&rdquo; — a prompt
        to certify or remove, not an automatic revocation. Completing a review
        records one audit event per certified member; it changes no membership.
      </p>
      {rosterQuery.isPending && <SkeletonCards />}
      {rosterQuery.isError && <ErrorNotice error={rosterQuery.error} />}
      {rosterQuery.data !== undefined && (
        <>
          <table className="data">
            <thead>
              <tr>
                <th>Certify</th>
                <th>Member</th>
                <th>Role</th>
                <th>Granted</th>
                <th>Review</th>
              </tr>
            </thead>
            <tbody>
              {rosterQuery.data.map((member) => {
                const age = daysSince(member.granted_at);
                const stale = age > STALE_AFTER_DAYS;
                return (
                  <tr key={member.user_id}>
                    <td>
                      <input
                        type="checkbox"
                        checked={checked.includes(member.user_id)}
                        onChange={() =>
                          setChecked((prev) =>
                            prev.includes(member.user_id)
                              ? prev.filter((id) => id !== member.user_id)
                              : [...prev, member.user_id],
                          )
                        }
                        aria-label={`Certify ${member.display_name}`}
                      />
                    </td>
                    <td>
                      {member.display_name} ({member.email})
                    </td>
                    <td>{member.role}</td>
                    <td>
                      {member.granted_at} ({age} days ago)
                    </td>
                    <td>{stale ? "due for review" : "current"}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          <div>
            <button
              type="button"
              disabled={review.isPending || checked.length === 0}
              onClick={() => review.mutate(checked)}
            >
              {review.isPending ? "Recording…" : `Complete review (${checked.length})`}
            </button>
          </div>
          {review.isError && <ErrorNotice error={review.error} />}
        </>
      )}
    </div>
  );
}

/* ----------------------------------------------------------------- members */

function MembersTab({ engagementId }: { engagementId: string }) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<string>("auditor");
  const rosterQuery = useRoster(engagementId);

  const invalidate = () =>
    void queryClient.invalidateQueries({ queryKey: ["members", engagementId] });
  const add = useMutation({
    mutationFn: (body: { email: string; role: string }) =>
      bffPost(`/api/bff/engagements/${engagementId}/members`, body),
    onSuccess: () => {
      setEmail("");
      toast.show("Member added.");
      invalidate();
    },
  });
  const remove = useMutation({
    mutationFn: (userId: string) =>
      bffDelete(`/api/bff/engagements/${engagementId}/members/${userId}`),
    onSuccess: () => {
      toast.show("Member removed.");
      invalidate();
    },
  });

  return (
    <div className="panel-stack">
      <p className="muted">
        Add an existing user by email — there is no invite flow that invents an
        account for a stranger. A role change is a remove + re-add, so the grant
        history stays auditable. You cannot remove yourself, and the last member
        cannot be removed.
      </p>
      <form
        className="panel-stack"
        onSubmit={(e) => {
          e.preventDefault();
          add.mutate({ email: email.trim(), role });
        }}
      >
        <label>
          Email
          <input
            type="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            placeholder="jane.doe@example.com"
            required
          />
        </label>
        <label>
          Role
          <select value={role} onChange={(e) => setRole(e.target.value)}>
            {MEMBER_ROLES.map((r) => (
              <option key={r} value={r}>
                {r}
              </option>
            ))}
          </select>
        </label>
        <div>
          <button type="submit" disabled={add.isPending || !email.trim()}>
            {add.isPending ? "Adding…" : "Add member"}
          </button>
        </div>
        {add.isError && <ErrorNotice error={add.error} />}
      </form>
      {rosterQuery.isPending && <SkeletonCards />}
      {rosterQuery.isError && <ErrorNotice error={rosterQuery.error} />}
      {rosterQuery.data !== undefined && (
        <table className="data">
          <thead>
            <tr>
              <th>Member</th>
              <th>Role</th>
              <th>Granted</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {rosterQuery.data.map((member) => (
              <tr key={member.user_id}>
                <td>
                  {member.display_name} ({member.email})
                </td>
                <td>{member.role}</td>
                <td>{member.granted_at}</td>
                <td>
                  <button
                    type="button"
                    disabled={remove.isPending}
                    onClick={() => remove.mutate(member.user_id)}
                  >
                    Remove
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {remove.isError && <ErrorNotice error={remove.error} />}
    </div>
  );
}

/* ------------------------------------------------------------ kill-switch */

function KillSwitchTab() {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [reason, setReason] = useState("");

  const stateQuery = useQuery({
    queryKey: ["kill-switch"],
    queryFn: () => bffGet<KillSwitchState>("/api/bff/admin/kill-switch"),
  });

  const setKillSwitch = useMutation({
    mutationFn: ({ active, killReason }: { active: boolean; killReason: string }) =>
      bffPost<KillSwitchState>("/api/bff/admin/kill-switch", {
        active,
        reason: killReason || undefined,
      }),
    onSuccess: (state) => {
      void queryClient.invalidateQueries({ queryKey: ["kill-switch"] });
      void queryClient.invalidateQueries({ queryKey: ["agent-runs"] });
      toast.show(
        state.active
          ? state.killed_run_ids && state.killed_run_ids.length > 0
            ? `Kill-switch ENGAGED — new agent runs, resumes, Ray turns, and LLM calls are halted. Force-killed ${state.killed_run_ids.length} run(s) mid-flight.`
            : "Kill-switch ENGAGED — new agent runs, resumes, Ray turns, and LLM calls are halted."
          : "Kill-switch disengaged — agent runs may start again.",
      );
    },
  });

  const state = stateQuery.data;

  return (
    <div className="panel-stack">
      <h3>Agent kill-switch</h3>
      <p className="muted">
        Admin only. Engaging halts all <em>new</em> agent runs, resumes, Ray turns, and
        LLM calls (the metered client refuses before contacting any provider) — and
        force-kills every graph execution already mid-flight: each killed run is
        persisted as <span className="mono">killed</span> with its partial step
        trace preserved. Every engage / disengage is an audited, append-only event.
      </p>
      {stateQuery.isPending ? (
        <SkeletonCards count={1} />
      ) : stateQuery.isError ? (
        <ErrorNotice error={stateQuery.error} />
      ) : state ? (
        <div>
          <p>
            Current state:{" "}
            <strong>{state.active ? "ENGAGED — agent runs halted" : "Disengaged"}</strong>
          </p>
          {state.changed_at ? (
            <p className="muted text-[13px]">
              Last changed {new Date(state.changed_at).toLocaleString("en-AU", { dateStyle: "medium", timeStyle: "short" })}
              {state.reason ? ` — ${state.reason}` : ""}
            </p>
          ) : null}
          {state.killed_run_ids && state.killed_run_ids.length > 0 ? (
            <p className="muted text-[13px]">
              Force-killed on engage:{" "}
              <span className="mono">{state.killed_run_ids.join(", ")}</span>
            </p>
          ) : null}
        </div>
      ) : null}
      <form
        className="panel-stack"
        onSubmit={(e) => {
          e.preventDefault();
          setKillSwitch.mutate({ active: !(state?.active ?? false), killReason: reason.trim() });
        }}
      >
        <label>
          Reason (recorded in the audit trail)
          <input
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            placeholder="e.g. runaway loop on engagement X"
            required
          />
        </label>
        <button type="submit" disabled={setKillSwitch.isPending}>
          {setKillSwitch.isPending
            ? "Working…"
            : state?.active
              ? "Disengage kill-switch"
              : "Engage kill-switch"}
        </button>
        {setKillSwitch.isError && <ErrorNotice error={setKillSwitch.error} />}
      </form>
    </div>
  );
}
