"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";

import { bffGet, bffPost, bffUpload } from "@/lib/client-api";
import type {
  DocumentSummary,
  EmbeddingJob,
  HybridSearchResult,
  PipelineRun,
  SearchResult,
} from "@/lib/types";
import { useToast } from "@/components/Toast";
import { ErrorNotice, SkeletonTable, StatusText } from "@/components/ui";

export function EvidencePanel({ engagementId }: { engagementId: string }) {
  return (
    <div className="panel-stack">
      <DocumentsSection engagementId={engagementId} />
      <SearchSection engagementId={engagementId} />
    </div>
  );
}

function DocumentsSection({ engagementId }: { engagementId: string }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const fileInput = useRef<HTMLInputElement>(null);
  const [uploadError, setUploadError] = useState<unknown>(null);

  const documentsKey = ["documents", engagementId];
  const { data, isLoading, error } = useQuery({
    queryKey: documentsKey,
    queryFn: () =>
      bffGet<DocumentSummary[]>(`/api/bff/engagements/${engagementId}/documents`),
  });

  const upload = useMutation({
    mutationFn: (file: File) => {
      const form = new FormData();
      form.append("file", file);
      return bffUpload<DocumentSummary>(
        `/api/bff/engagements/${engagementId}/documents`,
        form,
      );
    },
    onSuccess: (doc) => {
      toast.show(`Uploaded "${doc.original_filename}".`);
      setUploadError(null);
      if (fileInput.current) fileInput.current.value = "";
      void queryClient.invalidateQueries({ queryKey: documentsKey });
    },
    onError: (err) => setUploadError(err),
  });

  return (
    <section>
      <h2>Documents</h2>
      <p className="lede mt-1">Evidence uploaded to this engagement.</p>

      <div className="card mt-4 mb-4">
        <label className="kicker" htmlFor="doc-upload">
          Upload document
        </label>
        <div className="mt-1.5 flex flex-wrap gap-2.5">
          <input id="doc-upload" ref={fileInput} type="file" className="field max-w-[360px]" />
          <button
            className="btn btn-primary"
            disabled={upload.isPending}
            onClick={() => {
              const file = fileInput.current?.files?.[0];
              if (file) upload.mutate(file);
            }}
          >
            {upload.isPending ? "Uploading…" : "Upload"}
          </button>
        </div>
        {uploadError ? (
          <div className="mt-3">
            <ErrorNotice error={uploadError} />
          </div>
        ) : null}
      </div>

      <PipelineStatusSection engagementId={engagementId} />

      {isLoading ? <SkeletonTable rows={3} cols={5} /> : null}
      {error ? (
        <div className="mt-4">
          <ErrorNotice error={error} />
        </div>
      ) : null}
      {data && data.length === 0 ? (
        <p className="muted">No documents yet. Upload one above.</p>
      ) : null}
      {data && data.length > 0 ? (
        <table className="data">
          <thead>
            <tr>
              <th>Filename</th>
              <th>Type</th>
              <th>Status</th>
              <th>Note</th>
              <th>Semantic search</th>
            </tr>
          </thead>
          <tbody>
            {data.map((doc) => (
              <tr key={doc.id}>
                <td>{doc.original_filename}</td>
                <td className="mono">{doc.mime_type}</td>
                <td>{doc.status}</td>
                <td className="muted">
                  {doc.duplicate_of ? "Duplicate of an existing document (deduped by hash)" : "—"}
                </td>
                <td>
                  <EmbedAction engagementId={engagementId} documentId={doc.id} status={doc.status} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
    </section>
  );
}

/** Latest ingestion pipeline runs for this engagement — the audit record of every upload. */
function PipelineStatusSection({ engagementId }: { engagementId: string }) {
  const { data, isLoading, error } = useQuery({
    queryKey: ["pipeline-runs", engagementId],
    queryFn: () => bffGet<PipelineRun[]>(`/api/bff/engagements/${engagementId}/pipeline-runs`),
  });

  return (
    <div className="card mb-4">
      <div className="kicker">Ingestion pipeline</div>
      {isLoading ? <p className="muted mt-1.5">Loading pipeline runs…</p> : null}
      {error ? (
        <div className="mt-2">
          <ErrorNotice error={error} />
        </div>
      ) : null}
      {data && data.length === 0 ? (
        <p className="muted mt-1.5">No pipeline runs yet — upload a document above.</p>
      ) : null}
      {data && data.length > 0 && data[0] ? (
        <p className="mt-1.5">
          Latest run: <StatusText status={data[0].status} /> ·{" "}
          <span className="mono">{data[0].stage}</span> · {data[0].rows_in} rows in,{" "}
          {data[0].rows_deduped} deduped, {data[0].chunks_created} chunks created
          {data[0].error ? ` · error: ${data[0].error}` : ""} ·{" "}
          <span className="muted">{data.length} run(s) total.</span>
        </p>
      ) : null}
    </div>
  );
}

function EmbedAction({
  engagementId,
  documentId,
  status,
}: {
  engagementId: string;
  documentId: string;
  status: string;
}) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [jobError, setJobError] = useState<unknown>(null);

  const historyKey = ["embedding-jobs", engagementId, documentId];
  // The real job history for this document — survives navigating away, unlike a
  // job id held only in this component's memory. Polls every 2s only while the
  // latest job is still running, so a finished job costs no further requests.
  const history = useQuery({
    queryKey: historyKey,
    queryFn: () =>
      bffGet<EmbeddingJob[]>(
        `/api/bff/engagements/${engagementId}/documents/${documentId}/embedding-jobs`,
      ),
    refetchInterval: (query) => {
      const latest = query.state.data?.[0];
      return latest && (latest.status === "pending" || latest.status === "running")
        ? 2000
        : false;
    },
  });

  // Asynchronous jobs, not the synchronous `/embeddings` call: the first
  // embedding call in a fresh process loads the BGE-M3 model, which can take
  // minutes, and the sync call holds the request open for all of it.
  const startJob = useMutation({
    mutationFn: () =>
      bffPost<EmbeddingJob>(
        `/api/bff/engagements/${engagementId}/documents/${documentId}/embedding-jobs`,
      ),
    onSuccess: (job) => {
      toast.show(`Embedding job started (${job.status}).`);
      setJobError(null);
      void queryClient.invalidateQueries({ queryKey: historyKey });
    },
    onError: (err) => setJobError(err),
  });

  if (status !== "parsed") {
    return <span className="muted">Waiting on parsing…</span>;
  }

  const latest = history.data?.[0];
  const jobRunning =
    startJob.isPending ||
    (latest !== undefined && (latest.status === "pending" || latest.status === "running"));

  return (
    <div>
      <button className="btn" onClick={() => startJob.mutate()} disabled={jobRunning}>
        {jobRunning ? "Embedding…" : "Generate embeddings"}
      </button>
      {latest !== undefined ? (
        <p className="muted mt-1.5">
          Latest job: <StatusText status={latest.status} />
          {latest.status === "succeeded" ? ` · ${latest.embedded_count} chunk(s) embedded` : ""}
          {latest.status === "failed" && latest.error ? ` · ${latest.error}` : ""}
          {history.data && history.data.length > 1
            ? ` · ${history.data.length} job(s) total`
            : ""}
        </p>
      ) : null}
      {history.error ? (
        <div className="mt-1.5">
          <ErrorNotice error={history.error} />
        </div>
      ) : null}
      {jobError ? (
        <div className="mt-1.5">
          <ErrorNotice error={jobError} />
        </div>
      ) : null}
    </div>
  );
}

function SearchSection({ engagementId }: { engagementId: string }) {
  const [query, setQuery] = useState("");
  const [mode, setMode] = useState<"keyword" | "semantic" | "hybrid">("hybrid");
  const [submitted, setSubmitted] = useState<{ q: string; mode: string } | null>(null);

  const { data, isFetching, error } = useQuery({
    queryKey: ["search", engagementId, submitted?.q, submitted?.mode],
    queryFn: () =>
      submitted!.mode === "hybrid"
        ? bffGet<HybridSearchResult[]>(
            `/api/bff/engagements/${engagementId}/search/hybrid?q=${encodeURIComponent(
              submitted!.q,
            )}&limit=20`,
          )
        : bffGet<SearchResult[]>(
            `/api/bff/engagements/${engagementId}/search?q=${encodeURIComponent(
              submitted!.q,
            )}&mode=${submitted!.mode}`,
          ),
    enabled: submitted !== null && submitted.q.trim().length > 0,
  });

  return (
    <section>
      <h2>Search evidence</h2>
      <p className="lede mt-1">
        Hybrid (RRF-fused keyword + semantic) search across this engagement&apos;s evidence,
        by default — switch to keyword or semantic alone when you want one leg only.
        Semantic and hybrid search only return chunks that have been embedded.
      </p>
      <form
        className="my-4 flex flex-wrap gap-2.5"
        onSubmit={(e) => {
          e.preventDefault();
          setSubmitted({ q: query, mode });
        }}
      >
        <input
          className="field max-w-[420px]"
          placeholder="Search this engagement's evidence…"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          aria-label="Search query"
        />
        <select
          className="field max-w-[150px]"
          value={mode}
          onChange={(e) =>
            setMode(
              e.target.value === "semantic"
                ? "semantic"
                : e.target.value === "hybrid"
                  ? "hybrid"
                  : "keyword",
            )
          }
          aria-label="Search mode"
        >
          <option value="keyword">Keyword</option>
          <option value="semantic">Semantic</option>
          <option value="hybrid">Hybrid (fused)</option>
        </select>
        <button className="btn btn-primary" type="submit">
          Search
        </button>
      </form>

      {isFetching ? <p className="muted">Searching…</p> : null}
      {error ? (
        <div className="mt-4">
          <ErrorNotice error={error} />
        </div>
      ) : null}
      {submitted && data && data.length === 0 && !isFetching ? (
        <div className="notice">
          No matching evidence for &quot;{submitted.q}&quot;. For semantic search, remember chunks
          must be embedded first.
        </div>
      ) : null}
      {data && data.length > 0 ? (
        <div className="grid gap-2.5">
          {data.map((r) => (
            <div key={r.chunk_id} className="card">
              <div className="kicker">
                doc {r.document_id.slice(0, 8)}… · rank {r.rank.toFixed(4)}
                {"keyword_rank" in r
                  ? ` · fused ${(r as HybridSearchResult).fused_score.toFixed(4)} · keyword rank ${(r as HybridSearchResult).keyword_rank ?? "—"} · semantic rank ${(r as HybridSearchResult).semantic_rank ?? "—"}`
                  : ""}
              </div>
              <p className="mt-1.5">{r.text}</p>
            </div>
          ))}
        </div>
      ) : null}
    </section>
  );
}
