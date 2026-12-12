"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { bffGet, bffPost } from "@/lib/client-api";
import type { Finding, FindingEvidence, FindingSeverity } from "@/lib/types";
import { useToast } from "@/components/Toast";
import { ChunkViewer } from "@/components/ChunkViewer";
import { FindingChallengeBox } from "@/components/FindingChallengePanel";
import { ErrorNotice, SeverityChip, SkeletonCards, StatusText } from "@/components/ui";
import { ImageDocumentViewer } from "@/components/ImageDocumentViewer";
import { ReasoningTracePanel } from "@/components/ReasoningTracePanel";

const SEVERITIES: readonly FindingSeverity[] = ["critical", "high", "medium", "low"];

export function FindingsPanel({ engagementId }: { engagementId: string }) {
  const findingsKey = ["findings", engagementId];
  const { data, isLoading, error } = useQuery({
    queryKey: findingsKey,
    queryFn: () => bffGet<Finding[]>(`/api/bff/engagements/${engagementId}/findings`),
  });

  return (
    <div className="panel-stack">
      <section>
        <h2>Findings</h2>
        <p className="lede mt-1">
          Every finding passes through a <strong>mandatory human sign-off gate</strong>: it
          is created as a <em>draft</em>, then an Auditor or Fraud Analyst must confirm or reject it.
          Only those two roles may operate the gate — if your account isn&apos;t permitted, the
          confirm/reject action returns a clear error rather than being hidden.
        </p>
      </section>

      <CreateFindingForm engagementId={engagementId} findingsKey={findingsKey} />

      <div>
        {isLoading ? <SkeletonCards count={3} /> : null}
        {error ? <ErrorNotice error={error} /> : null}
        {data && data.length === 0 ? (
          <p className="muted">No findings yet. Draft one above.</p>
        ) : null}
        {data && data.length > 0 ? (
          <div className="grid gap-3">
            {data.map((finding) => (
              <FindingCard key={finding.id} finding={finding} findingsKey={findingsKey} />
            ))}
          </div>
        ) : null}
      </div>
    </div>
  );
}

function CreateFindingForm({
  engagementId,
  findingsKey,
}: {
  engagementId: string;
  findingsKey: string[];
}) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [severity, setSeverity] = useState<FindingSeverity>("high");
  const [controlId, setControlId] = useState("");

  const create = useMutation({
    mutationFn: () =>
      bffPost<Finding>(`/api/bff/engagements/${engagementId}/findings`, {
        title,
        description,
        severity,
        control_id: controlId.trim() === "" ? null : controlId.trim(),
      }),
    onSuccess: (finding) => {
      toast.show(`Draft finding "${finding.title}" created — awaiting sign-off.`);
      setTitle("");
      setDescription("");
      setControlId("");
      void queryClient.invalidateQueries({ queryKey: findingsKey });
    },
  });

  return (
    <section className="card">
      <h3>Draft a new finding</h3>
      <p className="muted mt-1.5">
        Available to Auditor, Fraud Analyst, and Compliance Manager.
      </p>
      <form
        className="mt-2.5 grid gap-2.5"
        onSubmit={(e) => {
          e.preventDefault();
          if (title.trim() && description.trim()) create.mutate();
        }}
      >
        <input
          className="field"
          placeholder="Title"
          value={title}
          onChange={(e) => setTitle(e.target.value)}
          aria-label="Finding title"
        />
        <textarea
          className="field"
          placeholder="Description"
          rows={3}
          value={description}
          onChange={(e) => setDescription(e.target.value)}
          aria-label="Finding description"
        />
        <div className="flex flex-wrap gap-2.5">
          <select
            className="field max-w-[160px]"
            value={severity}
            onChange={(e) => setSeverity(e.target.value as FindingSeverity)}
            aria-label="Severity"
          >
            {SEVERITIES.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
          <input
            className="field max-w-[200px]"
            placeholder="Control id (optional)"
            value={controlId}
            onChange={(e) => setControlId(e.target.value)}
            aria-label="Control id"
          />
          <button className="btn btn-primary" type="submit" disabled={create.isPending}>
            {create.isPending ? "Creating…" : "Create draft"}
          </button>
        </div>
      </form>
      {create.error ? (
        <div className="mt-3">
          <ErrorNotice error={create.error} />
        </div>
      ) : null}
    </section>
  );
}

function FindingCard({ finding, findingsKey }: { finding: Finding; findingsKey: string[] }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [rejectOpen, setRejectOpen] = useState(false);
  const [reason, setReason] = useState("");

  const invalidate = () => queryClient.invalidateQueries({ queryKey: findingsKey });

  const confirm = useMutation({
    mutationFn: () =>
      bffPost<Finding>(
        `/api/bff/engagements/${finding.engagement_id}/findings/${finding.id}/confirm`,
      ),
    onSuccess: () => {
      toast.show(`"${finding.title}" confirmed.`);
      void invalidate();
    },
  });

  const reject = useMutation({
    mutationFn: () =>
      bffPost<Finding>(
        `/api/bff/engagements/${finding.engagement_id}/findings/${finding.id}/reject`,
        { disposition_reason: reason },
      ),
    onSuccess: () => {
      toast.show(`"${finding.title}" rejected.`);
      setRejectOpen(false);
      setReason("");
      void invalidate();
    },
  });

  const isDraft = finding.status === "draft";
  const gateError = confirm.error ?? reject.error;

  return (
    <div className="card">
      <div className="flex items-start justify-between gap-4">
        <div>
          <div className="flex items-center gap-2">
            <SeverityChip severity={finding.severity} />
            <strong>{finding.title}</strong>
          </div>
          <p className="mb-1 mt-1.5">{finding.description}</p>
          <div className="muted">
            Status: <StatusText status={finding.status} />
            {finding.control_id ? ` · control ${finding.control_id}` : ""}
            {finding.disposition_reason
              ? ` · rejected: ${finding.disposition_reason}`
              : ""}
            {finding.ai_model_alias ? (
              <>
                {" · "}drafted by {finding.ai_model_alias}
                {finding.ai_cost_usd === null
                  ? " · cost unknown (unpriced model)"
                  : ` · $${finding.ai_cost_usd.toFixed(4)}`}
                {finding.ai_fallback_used ? (
                  <span className="text-risk-warning"> · fallback used</span>
                ) : null}
              </>
            ) : null}
          </div>
        </div>
      </div>

      {/* The human sign-off gate — only meaningful while the finding is a draft. */}
      {isDraft ? (
        <div className="mt-4">
          <div className="notice warn mb-2.5">
            Awaiting human sign-off. An Auditor or Fraud Analyst must confirm or reject this draft
            before it can appear in a report.
          </div>
          <div className="flex flex-wrap gap-2.5">
            <button
              className="btn btn-primary"
              onClick={() => confirm.mutate()}
              disabled={confirm.isPending}
            >
              {confirm.isPending ? "Confirming…" : "Confirm"}
            </button>
            <button
              className="btn btn-danger"
              onClick={() => setRejectOpen((v) => !v)}
              disabled={reject.isPending}
            >
              Reject…
            </button>
          </div>
          {rejectOpen ? (
            <div className="fade-in mt-2.5">
              <textarea
                className="field"
                rows={2}
                placeholder="Documented reason for rejection (required)"
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                aria-label="Rejection reason"
              />
              <button
                className="btn btn-danger mt-2"
                onClick={() => reject.mutate()}
                disabled={reason.trim().length === 0 || reject.isPending}
              >
                {reject.isPending ? "Rejecting…" : "Confirm rejection"}
              </button>
            </div>
          ) : null}
          {gateError ? (
            <div className="mt-3">
              <ErrorNotice error={gateError} />
            </div>
          ) : null}
        </div>
      ) : null}
      <FindingEvidenceView
        engagementId={finding.engagement_id}
        findingId={finding.id}
      />
      <ReasoningTracePanel
        engagementId={finding.engagement_id}
        findingId={finding.id}
      />
      <FindingChallengeBox finding={finding} />
    </div>
  );
}

/** Wave A — a finding's citations, with image evidence shown in place:
 * the photographed document's thumbnail and the cited span's page +
 * bounding box, expandable to the full image viewer. */
function FindingEvidenceView({
  engagementId,
  findingId,
}: {
  engagementId: string;
  findingId: string;
}) {
  const [viewingImageId, setViewingImageId] = useState<string | null>(null);
  const [openChunkId, setOpenChunkId] = useState<string | null>(null);
  const { data, isLoading, error } = useQuery({
    queryKey: ["finding-evidence", engagementId, findingId],
    queryFn: () =>
      bffGet<FindingEvidence[]>(
        `/api/bff/engagements/${engagementId}/findings/${findingId}/evidence`,
      ),
  });
  if (isLoading) return <p className="muted mt-4">Loading evidence…</p>;
  if (error)
    return (
      <div className="mt-4">
        <ErrorNotice error={error} />
      </div>
    );
  if (!data || data.length === 0) {
    return (
      <p className="muted mt-4">
        No evidence attached — this finding is not yet supported by cited source
        evidence.
      </p>
    );
  }
  return (
    <div className="mt-4">
      <h3>Evidence ({data.length})</h3>
      <ul className="grid gap-2.5">
        {data.map((item) => (
          <li key={item.id} className="card">
            <p>“{item.citation_text}”</p>
            <p className="muted mt-1">— source chunk {item.chunk_id.slice(0, 8)}…</p>
            <div className="mt-2">
              <button
                type="button"
                className="btn"
                onClick={() =>
                  setOpenChunkId((old) =>
                    old === item.chunk_id ? null : item.chunk_id,
                  )
                }
              >
                {openChunkId === item.chunk_id ? "Hide chunk" : "View chunk"}
              </button>
            </div>
            {openChunkId === item.chunk_id ? (
              <ChunkViewer
                engagementId={engagementId}
                chunkId={item.chunk_id}
                onClose={() => setOpenChunkId(null)}
              />
            ) : null}
            {item.document_id ? (
              <div className="mt-2">
                <p className="muted">
                  Image evidence — document {item.document_id.slice(0, 8)}…
                  {item.bbox
                    ? ` · page ${item.bbox.page_number}, bbox (${item.bbox.x0.toFixed(2)}, ${item.bbox.y0.toFixed(2)})–(${item.bbox.x1.toFixed(2)}, ${item.bbox.y1.toFixed(2)})`
                    : ""}
                </p>
                {/* eslint-disable-next-line @next/next/no-img-element */}
                <img
                  src={`/api/bff/engagements/${engagementId}/documents/${item.document_id}/preview?kind=thumbnail`}
                  alt="Image evidence thumbnail"
                  className="mt-2 max-w-[320px] rounded border"
                />
                <div className="mt-2">
                  <button
                    type="button"
                    className="btn"
                    onClick={() =>
                      setViewingImageId((old) =>
                        old === item.document_id ? null : item.document_id,
                      )
                    }
                  >
                    {viewingImageId === item.document_id
                      ? "Hide image viewer"
                      : "Open image viewer"}
                  </button>
                </div>
                {viewingImageId === item.document_id ? (
                  <ImageDocumentViewer
                    engagementId={engagementId}
                    documentId={item.document_id}
                  />
                ) : null}
              </div>
            ) : null}
          </li>
        ))}
      </ul>
    </div>
  );
}
