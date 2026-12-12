"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { bffGet, bffPost } from "@/lib/client-api";
import type {
  PbcComment,
  PbcCompleteness,
  PbcPortalView,
  PbcUpload,
  PbcUploadResult,
} from "@/lib/types";
import { useToast } from "@/components/Toast";
import { ErrorNotice, SkeletonCards } from "@/components/ui";

/**
 * Wave 3 — the client portal view, reached by magic link with no login.
 *
 * The client sees only their own items: their requests, their completeness,
 * their upload versions, and their comment threads. Uploads are checked on
 * arrival — if anything is missing or looks wrong, the prescreen flags it
 * immediately instead of waiting for a human to open the file.
 */
export function ClientPortalPanel({ token }: { token: string }) {
  const { data, isLoading, error } = useQuery({
    queryKey: ["portal-requests", token],
    queryFn: () =>
      bffGet<PbcPortalView>(`/api/bff/portal/${encodeURIComponent(token)}/requests`),
  });
  const completeness = useQuery({
    queryKey: ["portal-completeness", token],
    queryFn: () =>
      bffGet<PbcCompleteness>(
        `/api/bff/portal/${encodeURIComponent(token)}/completeness`,
      ),
  });
  return (
    <div className="panel-stack">
      <section className="panel" aria-labelledby="portal-heading">
        <h2 id="portal-heading">Your evidence requests</h2>
        <p>No account needed — this link is your access.</p>
        {isLoading ? (
          <SkeletonCards />
        ) : error || !data ? (
          <ErrorNotice
            error={
              error ??
              new Error(
                "This link is not valid — it may have expired or been revoked. Ask the auditor for a new one.",
              )
            }
          />
        ) : (
          <>
            <p>
              Signed in as {data.assignee_name || data.assignee_email} — no
              account needed, this link is your access.
            </p>
            {completeness.data && (
              <p>
                {completeness.data.percent_complete}% complete —{" "}
                {completeness.data.received} received,{" "}
                {completeness.data.outstanding} outstanding (
                {completeness.data.overdue} overdue) of {completeness.data.total}.
              </p>
            )}
            {data.requests.length === 0 ? (
              <p>No requests assigned to you yet.</p>
            ) : (
              data.requests.map((request) => (
                <ClientRequestCard key={request.id} token={token} requestId={request.id} />
              ))
            )}
          </>
        )}
      </section>
    </div>
  );
}

function ClientRequestCard({
  token,
  requestId,
}: {
  token: string;
  requestId: string;
}) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [comment, setComment] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [lastResult, setLastResult] = useState<PbcUploadResult | null>(null);
  const portal = useQuery({
    queryKey: ["portal-requests", token],
    queryFn: () =>
      bffGet<PbcPortalView>(`/api/bff/portal/${encodeURIComponent(token)}/requests`),
  });
  const request = portal.data?.requests.find((item) => item.id === requestId);
  const uploads = useQuery({
    queryKey: ["portal-uploads", token, requestId],
    queryFn: () =>
      bffGet<{ uploads: PbcUpload[] }>(
        `/api/bff/portal/${encodeURIComponent(token)}/requests/${requestId}/uploads`,
      ),
  });
  const comments = useQuery({
    queryKey: ["portal-comments", token, requestId],
    queryFn: () =>
      bffGet<{ comments: PbcComment[] }>(
        `/api/bff/portal/${encodeURIComponent(token)}/requests/${requestId}/comments`,
      ),
  });
  const addComment = useMutation({
    mutationFn: () =>
      bffPost<PbcComment>(
        `/api/bff/portal/${encodeURIComponent(token)}/requests/${requestId}/comments`,
        { body: comment },
      ),
    onSuccess: () => {
      toast.show("Comment added.");
      setComment("");
      void queryClient.invalidateQueries({
        queryKey: ["portal-comments", token, requestId],
      });
    },
    onError: (err) => toast.show(`Could not add the comment: ${err.message}`),
  });
  const upload = useMutation({
    mutationFn: async () => {
      if (!file) throw new Error("Choose a file first.");
      const form = new FormData();
      form.append("file", file, file.name);
      const response = await fetch(
        `/api/bff/portal/${encodeURIComponent(token)}/requests/${requestId}/upload`,
        { method: "POST", body: form },
      );
      if (!response.ok) {
        const problem = (await response.json().catch(() => null)) as {
          detail?: string;
        } | null;
        throw new Error(problem?.detail ?? `Upload failed (${response.status}).`);
      }
      return (await response.json()) as PbcUploadResult;
    },
    onSuccess: (result) => {
      setLastResult(result);
      setFile(null);
      toast.show(
        result.auto_accepted
          ? "Your file was received, checked, and accepted."
          : "Your file was received and checked — see the flags below.",
      );
      void queryClient.invalidateQueries({
        queryKey: ["portal-uploads", token, requestId],
      });
      void queryClient.invalidateQueries({ queryKey: ["portal-requests", token] });
      void queryClient.invalidateQueries({
        queryKey: ["portal-completeness", token],
      });
    },
    onError: (err) => toast.show(`Upload failed: ${err.message}`),
  });
  if (!request) return null;
  return (
    <section className="panel" aria-labelledby={`portal-request-${request.id}`}>
      <h2 id={`portal-request-${request.id}`}>{request.title}</h2>
      <p>
        {request.document_type_expected.replaceAll("_", " ")} — due{" "}
        {request.due_date ?? "no date"} — {request.effective_status}
      </p>
      {request.description && <p>{request.description}</p>}
      <form
        onSubmit={(event) => {
          event.preventDefault();
          upload.mutate();
        }}
      >
        <label>
          Upload the file
          <input
            type="file"
            onChange={(event) => setFile(event.target.files?.[0] ?? null)}
          />
        </label>
        <button type="submit" disabled={upload.isPending || !file}>
          Upload
        </button>
      </form>
      {lastResult && (
        <div>
          <p>
            Prescreen: {lastResult.prescreen.verdict.replaceAll("_", " ")} —{" "}
            {(lastResult.prescreen.confidence * 100).toFixed(0)}% confidence
            {lastResult.prescreen.llm_used ? "" : " (heuristic check)"}.
          </p>
          {lastResult.prescreen.gaps.length > 0 && (
            <ul>
              {lastResult.prescreen.gaps.map((gap) => (
                <li key={gap}>Flagged: {gap}</li>
              ))}
            </ul>
          )}
          {lastResult.prescreen.extracted_fields.length > 0 && (
            <ul>
              {lastResult.prescreen.extracted_fields.map((field) => (
                <li key={field.field}>
                  {field.field}: {field.value} — source:{" "}
                  <q>{field.source_snippet}</q>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
      {uploads.data && uploads.data.uploads.length > 0 && (
        <div>
          <h3>Your uploads</h3>
          <ul>
            {uploads.data.uploads.map((item) => (
              <li key={item.id}>
                v{item.version_number} — {item.filename}
                {item.is_current ? " (current)" : " (superseded — still retrievable)"}
              </li>
            ))}
          </ul>
        </div>
      )}
      <div>
        <h3>Comments</h3>
        {comments.data?.comments.map((item) => (
          <p key={item.id}>
            <strong>{item.author_label}</strong> ({item.author_kind}): {item.body}
          </p>
        ))}
        <form
          onSubmit={(event) => {
            event.preventDefault();
            addComment.mutate();
          }}
        >
          <label>
            Add a comment
            <input
              value={comment}
              onChange={(event) => setComment(event.target.value)}
              required
            />
          </label>
          <button type="submit" disabled={addComment.isPending}>
            Send
          </button>
        </form>
      </div>
    </section>
  );
}
