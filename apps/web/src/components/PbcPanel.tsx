"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { bffGet, bffPost } from "@/lib/client-api";
import type {
  PbcCompleteness,
  PbcMagicLink,
  PbcPrescreen,
  PbcRequest,
  PbcSetup,
  PbcTemplate,
} from "@/lib/types";
import { useToast } from "@/components/Toast";
import { ErrorNotice, SkeletonCards } from "@/components/ui";

/**
 * Wave 3 — PBC client portal with AI prescreen (auditor view).
 *
 * Sections: completeness dashboard, request list builder, prescreen review
 * queue (accept/reject, extracted fields with source snippets beside them),
 * roll-forward templates, magic links, reminders, setup checklist.
 *
 * A prescreen is never auto-accepted below the confidence threshold or with
 * a verdict other than a confident match — those wait here for a human.
 */
export function PbcPanel({ engagementId }: { engagementId: string }) {
  return (
    <div className="panel-stack">
      <CompletenessSection engagementId={engagementId} />
      <RequestsSection engagementId={engagementId} />
      <ReviewQueueSection engagementId={engagementId} />
      <TemplatesSection engagementId={engagementId} />
      <MagicLinksSection engagementId={engagementId} />
      <RemindersSection engagementId={engagementId} />
      <SetupSection engagementId={engagementId} />
    </div>
  );
}

function CompletenessSection({ engagementId }: { engagementId: string }) {
  const { data, isLoading, error } = useQuery({
    queryKey: ["pbc-completeness", engagementId],
    queryFn: () =>
      bffGet<PbcCompleteness>(
        `/api/bff/engagements/${engagementId}/pbc/completeness`,
      ),
  });
  return (
    <section className="panel" aria-labelledby="pbc-completeness-heading">
      <h2 id="pbc-completeness-heading">Completeness — live</h2>
      {isLoading ? (
        <SkeletonCards />
      ) : error || !data ? (
        <ErrorNotice error={error ?? "Unknown error."} />
      ) : (
        <>
          <p>
            {data.percent_complete}% complete — {data.received} received,{" "}
            {data.outstanding} outstanding ({data.overdue} overdue),{" "}
            {data.waived} waived, of {data.total} requests.
          </p>
          <p>
            Overdue is computed from the due date on every read: a
            still-requested item past its due date is overdue, with no job
            needed to re-label it.
          </p>
        </>
      )}
    </section>
  );
}

function RequestsSection({ engagementId }: { engagementId: string }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const key = ["pbc-requests", engagementId];
  const { data, isLoading, error } = useQuery({
    queryKey: key,
    queryFn: () =>
      bffGet<{ requests: PbcRequest[] }>(
        `/api/bff/engagements/${engagementId}/pbc/requests`,
      ),
  });
  const [title, setTitle] = useState("");
  const [documentType, setDocumentType] = useState("bank_statement");
  const [assigneeName, setAssigneeName] = useState("");
  const [assigneeEmail, setAssigneeEmail] = useState("");
  const [dueDate, setDueDate] = useState("");
  const [priority, setPriority] = useState("medium");
  const create = useMutation({
    mutationFn: () =>
      bffPost<PbcRequest>(
        `/api/bff/engagements/${engagementId}/pbc/requests`,
        {
          title,
          document_type_expected: documentType,
          assignee_name: assigneeName,
          assignee_email: assigneeEmail,
          due_date: dueDate || null,
          priority,
        },
      ),
    onSuccess: () => {
      toast.show("Request created — its due-soon nudge is scheduled.");
      setTitle("");
      setAssigneeName("");
      setAssigneeEmail("");
      setDueDate("");
      void queryClient.invalidateQueries({ queryKey: key });
      void queryClient.invalidateQueries({
        queryKey: ["pbc-completeness", engagementId],
      });
    },
    onError: (err) => toast.show(`Could not create the request: ${err.message}`),
  });
  const waive = useMutation({
    mutationFn: (requestId: string) =>
      bffPost<PbcRequest>(
        `/api/bff/engagements/${engagementId}/pbc/requests/${requestId}/waive`,
        { reason: "Waived by the auditor." },
      ),
    onSuccess: () => {
      toast.show("Request waived.");
      void queryClient.invalidateQueries({ queryKey: key });
      void queryClient.invalidateQueries({
        queryKey: ["pbc-completeness", engagementId],
      });
    },
    onError: (err) => toast.show(`Could not waive the request: ${err.message}`),
  });
  return (
    <section className="panel" aria-labelledby="pbc-requests-heading">
      <h2 id="pbc-requests-heading">Evidence requests — request list builder</h2>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          create.mutate();
        }}
      >
        <label>
          Title
          <input
            value={title}
            onChange={(event) => setTitle(event.target.value)}
            required
            placeholder="Bank statements — June"
          />
        </label>
        <label>
          Document type expected
          <select
            value={documentType}
            onChange={(event) => setDocumentType(event.target.value)}
          >
            {[
              "bank_statement",
              "trial_balance",
              "general_ledger",
              "invoice",
              "payroll",
              "tax_return",
              "financial_statements",
              "board_minutes",
              "contract",
              "insurance",
            ].map((type) => (
              <option key={type} value={type}>
                {type.replaceAll("_", " ")}
              </option>
            ))}
          </select>
        </label>
        <label>
          Assignee name
          <input
            value={assigneeName}
            onChange={(event) => setAssigneeName(event.target.value)}
            placeholder="Client contact"
          />
        </label>
        <label>
          Assignee email
          <input
            type="email"
            value={assigneeEmail}
            onChange={(event) => setAssigneeEmail(event.target.value)}
            placeholder="client@example.com"
          />
        </label>
        <label>
          Due date
          <input
            type="date"
            value={dueDate}
            onChange={(event) => setDueDate(event.target.value)}
          />
        </label>
        <label>
          Priority
          <select
            value={priority}
            onChange={(event) => setPriority(event.target.value)}
          >
            <option value="low">Low</option>
            <option value="medium">Medium</option>
            <option value="high">High</option>
          </select>
        </label>
        <button type="submit" disabled={create.isPending}>
          Add request
        </button>
      </form>
      {isLoading ? (
        <SkeletonCards />
      ) : error || !data ? (
        <ErrorNotice error={error ?? "Unknown error."} />
      ) : (
        <>
      {data.requests.length === 0 ? (
        <p>No requests yet — add the first one above.</p>
      ) : (
        <ul>
          {data.requests.map((request) => (
            <li key={request.id}>
              <strong>{request.title}</strong> —{" "}
              {request.document_type_expected.replaceAll("_", " ")} —{" "}
              {request.assignee_email || "no assignee yet"} — due{" "}
              {request.due_date ?? "no date"} — {request.effective_status}
              {request.status === "requested" && (
                <button
                  type="button"
                  onClick={() => waive.mutate(request.id)}
                  disabled={waive.isPending}
                >
                  Waive
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
        </>
      )}
    </section>
  );
}

function ReviewQueueSection({ engagementId }: { engagementId: string }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const key = ["pbc-review-queue", engagementId];
  const { data, isLoading, error } = useQuery({
    queryKey: key,
    queryFn: () =>
      bffGet<{ queue: PbcPrescreen[]; count: number; note: string }>(
        `/api/bff/engagements/${engagementId}/pbc/prescreens/review-queue`,
      ),
  });
  // The setup is read from the same cache key as the Setup section below, so
  // no second fetch happens. Accept is disabled while ingestion is unwired:
  // the backend fails closed (the upload stays queued), so offering Accept
  // would only promise an ingest that cannot happen.
  const setupQuery = useQuery({
    queryKey: ["pbc-setup", engagementId],
    queryFn: () =>
      bffGet<PbcSetup>(`/api/bff/engagements/${engagementId}/pbc/setup`),
  });
  const ingestionWired = setupQuery.data?.ingestion_wired ?? null;
  const accept = useMutation({
    mutationFn: (prescreenId: string) =>
      bffPost<PbcPrescreen>(
        `/api/bff/engagements/${engagementId}/pbc/prescreens/${prescreenId}/accept`,
        {},
      ),
    onSuccess: () => {
      toast.show("Accepted — the upload is now in the evidence corpus.");
      void queryClient.invalidateQueries({ queryKey: key });
      void queryClient.invalidateQueries({
        queryKey: ["pbc-completeness", engagementId],
      });
    },
    onError: (err) => toast.show(`Accept failed: ${err.message}`),
  });
  const reject = useMutation({
    mutationFn: (prescreenId: string) =>
      bffPost<PbcPrescreen>(
        `/api/bff/engagements/${engagementId}/pbc/prescreens/${prescreenId}/reject`,
        { reason: "Rejected by the auditor — see the gaps." },
      ),
    onSuccess: () => {
      toast.show("Rejected — the request stays open.");
      void queryClient.invalidateQueries({ queryKey: key });
    },
    onError: (err) => toast.show(`Reject failed: ${err.message}`),
  });
  return (
    <section className="panel" aria-labelledby="pbc-review-heading">
      <h2 id="pbc-review-heading">Prescreen review queue</h2>
      <p>
        Every item here needs a human decision. A prescreen is never
        auto-accepted below the confidence threshold or with a verdict other
        than a confident match.
      </p>
      {ingestionWired === false ? (
        <p className="notice mt-2">
          Ingestion is not wired yet — Accept is disabled because an accepted
          upload cannot feed the evidence corpus until it is. Items stay in
          this queue until the ingestion bridge is wired.
        </p>
      ) : null}
      {isLoading ? (
        <SkeletonCards />
      ) : error || !data ? (
        <ErrorNotice error={error ?? "Unknown error."} />
      ) : (
        <>
          {data.queue.length === 0 ? (
        <p>Nothing waiting for review.</p>
      ) : (
        <ul>
          {data.queue.map((prescreen) => (
            <li key={prescreen.id}>
              <strong>{prescreen.verdict.replaceAll("_", " ")}</strong> —{" "}
              {(prescreen.confidence * 100).toFixed(0)}% confidence —{" "}
              {prescreen.llm_used ? prescreen.model_alias : "heuristic prescreen (no LLM)"}
              {prescreen.extracted_fields.length > 0 && (
                <ul>
                  {prescreen.extracted_fields.map((field) => (
                    <li key={field.field}>
                      {field.field}: {field.value} — source:{" "}
                      <q>{field.source_snippet}</q>
                    </li>
                  ))}
                </ul>
              )}
              {prescreen.gaps.length > 0 && (
                <ul>
                  {prescreen.gaps.map((gap) => (
                    <li key={gap}>Gap: {gap}</li>
                  ))}
                </ul>
              )}
              <button
                type="button"
                onClick={() => accept.mutate(prescreen.id)}
                disabled={accept.isPending || ingestionWired === false}
                title={
                  ingestionWired === false
                    ? "Ingestion is not wired — accepted uploads cannot feed the evidence corpus yet"
                    : undefined
                }
              >
                Accept — ingest into evidence
              </button>{" "}
              <button
                type="button"
                onClick={() => reject.mutate(prescreen.id)}
                disabled={reject.isPending}
              >
                Reject
              </button>
            </li>
          ))}
        </ul>
      )}
        </>
      )}
    </section>
  );
}

function TemplatesSection({ engagementId }: { engagementId: string }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const key = ["pbc-templates", engagementId];
  const { data, isLoading, error } = useQuery({
    queryKey: key,
    queryFn: () =>
      bffGet<{ templates: PbcTemplate[] }>(
        `/api/bff/engagements/${engagementId}/pbc/templates`,
      ),
  });
  const [periodLabel, setPeriodLabel] = useState("FY2026");
  const [newPeriodLabel, setNewPeriodLabel] = useState("FY2027");
  const [dueDate, setDueDate] = useState("");
  const save = useMutation({
    mutationFn: () =>
      bffPost<PbcTemplate>(
        `/api/bff/engagements/${engagementId}/pbc/templates`,
        { name: `Roll-forward from ${periodLabel}`, period_label: periodLabel, new_period_label: newPeriodLabel },
      ),
    onSuccess: () => {
      toast.show("Template saved.");
      void queryClient.invalidateQueries({ queryKey: key });
    },
    onError: (err) => toast.show(`Could not save the template: ${err.message}`),
  });
  const rollForward = useMutation({
    mutationFn: (templateId: string) =>
      bffPost<{ requests: PbcRequest[]; count: number; note: string }>(
        `/api/bff/engagements/${engagementId}/pbc/templates/${templateId}/roll-forward`,
        { period_label: newPeriodLabel, due_date: dueDate || null },
      ),
    onSuccess: (result) => {
      toast.show(`Rolled forward: ${result.count} draft requests created. ${result.note}`);
      void queryClient.invalidateQueries({ queryKey: ["pbc-requests", engagementId] });
    },
    onError: (err) => toast.show(`Roll-forward failed: ${err.message}`),
  });
  return (
    <section className="panel" aria-labelledby="pbc-templates-heading">
      <h2 id="pbc-templates-heading">Roll-forward templates</h2>
      <label>
        Source period
        <input value={periodLabel} onChange={(event) => setPeriodLabel(event.target.value)} />
      </label>
      <label>
        New period
        <input value={newPeriodLabel} onChange={(event) => setNewPeriodLabel(event.target.value)} />
      </label>
      <label>
        Due date for the new period
        <input type="date" value={dueDate} onChange={(event) => setDueDate(event.target.value)} />
      </label>
      <button type="button" onClick={() => save.mutate()} disabled={save.isPending}>
        Save template from {periodLabel}
      </button>
      {isLoading ? (
        <SkeletonCards />
      ) : error || !data ? (
        <ErrorNotice error={error ?? "Unknown error."} />
      ) : (
        <>
      <p>
        Save last period&apos;s request list as a template, then roll it
        forward into the new period as drafts — the assignee stays blank
        until you set the client for each request.
      </p>
      {data.templates.length === 0 ? (
        <p>No templates yet.</p>
      ) : (
        <ul>
          {data.templates.map((template) => (
            <li key={template.id}>
              <strong>{template.name}</strong> — {template.items.length} items —{" "}
              {template.period_label}
              <button
                type="button"
                onClick={() => rollForward.mutate(template.id)}
                disabled={rollForward.isPending}
              >
                Roll forward to {newPeriodLabel}
              </button>
            </li>
          ))}
        </ul>
      )}
        </>
      )}
    </section>
  );
}

function MagicLinksSection({ engagementId }: { engagementId: string }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const key = ["pbc-magic-links", engagementId];
  const { data, isLoading, error } = useQuery({
    queryKey: key,
    queryFn: () =>
      bffGet<{ magic_links: PbcMagicLink[] }>(
        `/api/bff/engagements/${engagementId}/pbc/magic-links`,
      ),
  });
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [newLink, setNewLink] = useState<string | null>(null);
  const create = useMutation({
    mutationFn: () =>
      bffPost<PbcMagicLink>(
        `/api/bff/engagements/${engagementId}/pbc/magic-links`,
        { assignee_email: email, assignee_name: name },
      ),
    onSuccess: (link) => {
      setNewLink(link.url_path ?? null);
      toast.show("Magic link created — copy it now; the token is shown once.");
      setEmail("");
      setName("");
      void queryClient.invalidateQueries({ queryKey: key });
    },
    onError: (err) => toast.show(`Could not create the link: ${err.message}`),
  });
  const revoke = useMutation({
    mutationFn: (linkId: string) =>
      bffPost<PbcMagicLink>(
        `/api/bff/engagements/${engagementId}/pbc/magic-links/${linkId}/revoke`,
        {},
      ),
    onSuccess: () => {
      toast.show("Magic link revoked.");
      void queryClient.invalidateQueries({ queryKey: key });
    },
    onError: (err) => toast.show(`Could not revoke the link: ${err.message}`),
  });
  return (
    <section className="panel" aria-labelledby="pbc-magic-links-heading">
      <h2 id="pbc-magic-links-heading">Client access — magic links</h2>
      <p>
        Client seats are free: a client needs no account and no login — a
        magic link is their access, scoped to their own items only.
      </p>
      {isLoading ? (
        <SkeletonCards />
      ) : error || !data ? (
        <ErrorNotice error={error ?? "Unknown error."} />
      ) : (
        <>
          <form
        onSubmit={(event) => {
          event.preventDefault();
          create.mutate();
        }}
      >
        <label>
          Client email
          <input
            type="email"
            value={email}
            onChange={(event) => setEmail(event.target.value)}
            required
          />
        </label>
        <label>
          Client name
          <input value={name} onChange={(event) => setName(event.target.value)} />
        </label>
        <button type="submit" disabled={create.isPending}>
          Create magic link
        </button>
      </form>
      {newLink && (
        <p>
          New link (shown once — copy it now): <code>{newLink}</code>
        </p>
      )}
      {data.magic_links.length === 0 ? (
        <p>No magic links yet.</p>
      ) : (
        <ul>
          {data.magic_links.map((link) => (
            <li key={link.id}>
              {link.assignee_email} — expires {link.expires_at} —{" "}
              {link.revoked ? "revoked" : "active"}
              {!link.revoked && (
                <button
                  type="button"
                  onClick={() => revoke.mutate(link.id)}
                  disabled={revoke.isPending}
                >
                  Revoke
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
        </>
      )}
    </section>
  );
}

function RemindersSection({ engagementId }: { engagementId: string }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const { data, isLoading, error } = useQuery({
    queryKey: ["pbc-reminders", engagementId],
    queryFn: () =>
      bffGet<{ reminders: { id: string; request_id: string; kind: string; scheduled_for: string; status: string }[] }>(
        `/api/bff/engagements/${engagementId}/pbc/reminders`,
      ),
  });
  const runDue = useMutation({
    mutationFn: () =>
      bffPost<{ due: number; sent: number; delivery: string }>(
        `/api/bff/engagements/${engagementId}/pbc/reminders/run-due`,
        {},
      ),
    onSuccess: (result) => {
      toast.show(`Due reminders: ${result.due}, sent: ${result.sent}. ${result.delivery}`);
      void queryClient.invalidateQueries({ queryKey: ["pbc-reminders", engagementId] });
    },
    onError: (err) => toast.show(`Run-due failed: ${err.message}`),
  });
  return (
    <section className="panel" aria-labelledby="pbc-reminders-heading">
      <h2 id="pbc-reminders-heading">Reminders — due-date nudges</h2>
      <p>
        Creating a request auto-schedules a nudge 3 days before its due
        date. With no mail service wired, run-due lists the due reminders
        but never marks them sent.
      </p>
      {isLoading ? (
        <SkeletonCards />
      ) : error || !data ? (
        <ErrorNotice error={error ?? "Unknown error."} />
      ) : (
        <>
          <button type="button" onClick={() => runDue.mutate()} disabled={runDue.isPending}>
        Run due reminders now
      </button>
      {data.reminders.length === 0 ? (
        <p>No reminders scheduled.</p>
      ) : (
        <ul>
          {data.reminders.map((reminder) => (
            <li key={reminder.id}>
              {reminder.kind} — {reminder.scheduled_for} — {reminder.status}
            </li>
          ))}
        </ul>
      )}
        </>
      )}
    </section>
  );
}

function SetupSection({ engagementId }: { engagementId: string }) {
  const { data, isLoading, error } = useQuery({
    queryKey: ["pbc-setup", engagementId],
    queryFn: () =>
      bffGet<PbcSetup>(`/api/bff/engagements/${engagementId}/pbc/setup`),
  });
  return (
    <section className="panel" aria-labelledby="pbc-setup-heading">
      <h2 id="pbc-setup-heading">Setup — what is configured</h2>
      {isLoading ? (
        <SkeletonCards />
      ) : error || !data ? (
        <ErrorNotice error={error ?? "Unknown error."} />
      ) : (
        <>
      <p>Prescreen: {data.prescreen_mode}</p>
      <p>
        Ingestion wired: {data.ingestion_wired ? "yes" : "no — accepted uploads cannot feed the evidence corpus until it is"}.
      </p>
      <p>
        Inbound email:{" "}
        {data.inbound_email_configured
          ? `configured (${data.inbound_email_address})`
          : "not configured — clients can still upload through the portal"}
        .
      </p>
      <p>
        Reminder mail:{" "}
        {data.reminder_mail_configured ? "configured" : "not configured"}.
      </p>
      <p>{data.client_seats}</p>
      <ul>
        {data.inbound_email_steps.map((step) => (
          <li key={step}>{step}</li>
        ))}
        {data.prescreen_llm_steps.map((step) => (
          <li key={step}>{step}</li>
        ))}
        {data.reminder_mail_steps.map((step) => (
          <li key={step}>{step}</li>
        ))}
      </ul>
        </>
      )}
    </section>
  );
}
