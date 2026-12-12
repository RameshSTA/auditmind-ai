"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";

import { bffGet, bffPost, bffUpload } from "@/lib/client-api";
import type {
  ArchiveMember,
  DocumentSummary,
  EmbeddingJob,
  Finding,
  FindingEvidence,
  HybridSearchResult,
  PipelineRun,
  RetrievalTrace,
  SearchResult,
  SupportedFormats,
} from "@/lib/types";
import { useToast } from "@/components/Toast";
import { ErrorNotice, SkeletonTable, StatusText } from "@/components/ui";
import { ChunkViewer } from "@/components/ChunkViewer";
import { ImageDocumentViewer } from "@/components/ImageDocumentViewer";
import { MultimodalPanel } from "@/components/MultimodalPanel";

export function EvidencePanel({ engagementId }: { engagementId: string }) {
  return (
    <div className="panel-stack">
      <DocumentsSection engagementId={engagementId} />
      <MultimodalPanel engagementId={engagementId} />
      <SearchSection engagementId={engagementId} />
      <RetrievalTracesSection engagementId={engagementId} />
    </div>
  );
}

type UploadState = {
  name: string;
  status: "queued" | "uploading" | "done" | "error";
  detail: string | null;
};

function DocumentsSection({ engagementId }: { engagementId: string }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const fileInput = useRef<HTMLInputElement>(null);
  const [uploads, setUploads] = useState<UploadState[]>([]);
  const [isDragging, setIsDragging] = useState(false);
  const [viewingImageId, setViewingImageId] = useState<string | null>(null);
  const [expandedArchiveId, setExpandedArchiveId] = useState<string | null>(null);

  const documentsKey = ["documents", engagementId];
  const { data, isLoading, error } = useQuery({
    queryKey: documentsKey,
    queryFn: () =>
      bffGet<DocumentSummary[]>(`/api/bff/engagements/${engagementId}/documents`),
  });

  // Wave A — the formats the API actually accepts, so the file picker
  // can never offer a format the upload would reject.
  const formatsQuery = useQuery({
    queryKey: ["supported-formats", engagementId],
    queryFn: () =>
      bffGet<SupportedFormats>(
        `/api/bff/engagements/${engagementId}/ingestion/supported-formats`,
      ),
  });
  const accept = formatsQuery.data?.mime_types.join(",") ?? "";

  const uploadFiles = async (files: File[]) => {
    if (files.length === 0) return;
    const fresh: UploadState[] = files.map((file) => ({
      name: file.name,
      status: "queued",
      detail: null,
    }));
    setUploads((old) => [...fresh, ...old]);
    for (let index = 0; index < files.length; index += 1) {
      const file = files[index]!;
      setUploads((old) =>
        old.map((entry, i) =>
          entry.name === file.name && i === index
            ? { ...entry, status: "uploading" as const }
            : entry,
        ),
      );
      try {
        const form = new FormData();
        form.append("file", file);
        const doc = await bffUpload<DocumentSummary>(
          `/api/bff/engagements/${engagementId}/documents`,
          form,
        );
        setUploads((old) =>
          old.map((entry, i) =>
            i === index
              ? {
                  ...entry,
                  status: "done" as const,
                  detail: `Uploaded — ${doc.status}.`,
                }
              : entry,
          ),
        );
        toast.show(`Uploaded "${doc.original_filename}".`);
      } catch (err) {
        setUploads((old) =>
          old.map((entry, i) =>
            i === index
              ? {
                  ...entry,
                  status: "error" as const,
                  detail: err instanceof Error ? err.message : "Upload failed.",
                }
              : entry,
          ),
        );
      }
    }
    if (fileInput.current) fileInput.current.value = "";
    void queryClient.invalidateQueries({ queryKey: documentsKey });
  };

  return (
    <section>
      <h2>Documents</h2>
      <p className="lede mt-1">Evidence uploaded to this engagement.</p>

      <div
        className="card mt-4 mb-4"
        onDragOver={(event) => {
          event.preventDefault();
          setIsDragging(true);
        }}
        onDragLeave={() => setIsDragging(false)}
        onDrop={(event) => {
          event.preventDefault();
          setIsDragging(false);
          void uploadFiles(Array.from(event.dataTransfer.files));
        }}
      >
        <label className="kicker" htmlFor="doc-upload">
          Upload documents — images, PDF, DOCX, XLSX, CSV, TXT, Markdown, HTML,
          email, or a ZIP archive
        </label>
        <p className="muted mt-1">
          {isDragging
            ? "Drop files to upload them."
            : "Drag files here, or choose them below. Each file uploads separately and reports its own status."}
        </p>
        <div className="mt-1.5 flex flex-wrap gap-2.5">
          <input
            id="doc-upload"
            ref={fileInput}
            type="file"
            multiple
            accept={accept || undefined}
            className="field max-w-[360px]"
          />
          <button
            className="btn btn-primary"
            onClick={() => {
              const files = fileInput.current?.files;
              if (files && files.length > 0) void uploadFiles(Array.from(files));
            }}
          >
            Upload
          </button>
        </div>
        {formatsQuery.data ? (
          <p className="muted mt-2">
            Accepted: {formatsQuery.data.mime_types.length} formats · max file{" "}
            {(formatsQuery.data.max_upload_size_bytes / 1024 / 1024).toFixed(0)} MB ·
            ZIP archives expand into their members (max{" "}
            {formatsQuery.data.max_archive_members} files).
          </p>
        ) : null}
        {uploads.length > 0 ? (
          <ul className="mt-3 grid gap-1.5" aria-label="Upload status">
            {uploads.map((upload, index) => (
              <li key={`${upload.name}-${index}`} className="text-[13px]">
                <StatusText status={upload.status} /> {upload.name}
                {upload.detail ? (
                  <span className="muted"> — {upload.detail}</span>
                ) : null}
              </li>
            ))}
          </ul>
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
              <th>View</th>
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
                <td>
                  {doc.is_image ? (
                    <button
                      type="button"
                      className="btn"
                      onClick={() =>
                        setViewingImageId((old) => (old === doc.id ? null : doc.id))
                      }
                    >
                      {viewingImageId === doc.id ? "Hide image" : "View image"}
                    </button>
                  ) : doc.mime_type === "application/zip" ||
                    doc.mime_type === "application/x-zip-compressed" ? (
                    <button
                      type="button"
                      className="btn"
                      onClick={() =>
                        setExpandedArchiveId((old) => (old === doc.id ? null : doc.id))
                      }
                    >
                      {expandedArchiveId === doc.id ? "Hide members" : "Members"}
                    </button>
                  ) : (
                    <span className="muted">—</span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
      {viewingImageId ? (
        <ImageDocumentViewer engagementId={engagementId} documentId={viewingImageId} />
      ) : null}
      {expandedArchiveId ? (
        <ArchiveMembersSection engagementId={engagementId} documentId={expandedArchiveId} />
      ) : null}
    </section>
  );
}

/** The members of one uploaded ZIP archive, with per-member status. */
function ArchiveMembersSection({
  engagementId,
  documentId,
}: {
  engagementId: string;
  documentId: string;
}) {
  const { data, isLoading, error } = useQuery({
    queryKey: ["archive-members", engagementId, documentId],
    queryFn: () =>
      bffGet<ArchiveMember[]>(
        `/api/bff/engagements/${engagementId}/documents/${documentId}/archive-members`,
      ),
  });
  if (isLoading) return <p className="muted mt-4">Loading archive members…</p>;
  if (error)
    return (
      <div className="mt-4">
        <ErrorNotice error={error} />
      </div>
    );
  if (!data || data.length === 0)
    return <p className="muted mt-4">No members recorded for this archive.</p>;
  return (
    <div className="card mt-4">
      <div className="kicker">Archive members</div>
      <table className="data mt-2" aria-label="Archive members">
        <thead>
          <tr>
            <th scope="col">File</th>
            <th scope="col">Type</th>
            <th scope="col">Status</th>
            <th scope="col">Note</th>
          </tr>
        </thead>
        <tbody>
          {data.map((member) => (
            <tr key={member.id}>
              <td>{member.member_filename}</td>
              <td className="mono">{member.member_mime_type}</td>
              <td>{member.status}</td>
              <td className="muted">{member.error ?? "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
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
  const [openChunkId, setOpenChunkId] = useState<string | null>(null);
  const toast = useToast();
  const queryClient = useQueryClient();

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

  // Save a search hit as a draft finding with the chunk attached as evidence,
  // so the search → finding flow needs no hand-typing of chunk ids. The
  // finding lands as a draft awaiting sign-off, exactly like a manually
  // created one.
  const saveAsFinding = useMutation({
    mutationFn: async (r: SearchResult | HybridSearchResult) => {
      const finding = await bffPost<Finding>(
        `/api/bff/engagements/${engagementId}/findings`,
        {
          title: `Evidence hit: ${r.text.slice(0, 80)}${r.text.length > 80 ? "…" : ""}`,
          description: `From search "${submitted?.q ?? ""}": ${r.text}`,
          severity: "medium",
          control_id: null,
        },
      );
      await bffPost<FindingEvidence>(
        `/api/bff/engagements/${engagementId}/findings/${finding.id}/evidence`,
        {
          chunk_id: r.chunk_id,
          citation_text: r.text,
          document_id: r.document_id,
        },
      );
      return finding;
    },
    onSuccess: (finding) => {
      toast.show(
        `Draft finding "${finding.title}" created with the chunk attached — awaiting sign-off.`,
      );
      void queryClient.invalidateQueries({ queryKey: ["findings", engagementId] });
    },
    onError: (err) => toast.show(`Could not save as finding: ${err.message}`),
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
              <div className="mt-2 flex flex-wrap gap-2">
                <button
                  type="button"
                  className="btn"
                  onClick={() => setOpenChunkId(r.chunk_id)}
                >
                  View chunk
                </button>
                <button
                  type="button"
                  className="btn"
                  onClick={() => saveAsFinding.mutate(r)}
                  disabled={saveAsFinding.isPending}
                >
                  Save as finding
                </button>
              </div>
            </div>
          ))}
        </div>
      ) : null}
      {openChunkId ? (
        <ChunkViewer
          engagementId={engagementId}
          chunkId={openChunkId}
          onClose={() => setOpenChunkId(null)}
        />
      ) : null}
    </section>
  );
}

function RetrievalTracesSection({ engagementId }: { engagementId: string }) {
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const tracesQuery = useQuery({
    queryKey: ["retrieval-traces", engagementId],
    queryFn: () =>
      bffGet<RetrievalTrace[]>(`/api/bff/engagements/${engagementId}/search/traces`),
  });
  const selectedQuery = useQuery({
    queryKey: ["retrieval-trace", engagementId, selectedId],
    queryFn: () =>
      bffGet<RetrievalTrace>(
        `/api/bff/engagements/${engagementId}/search/traces/${selectedId}`,
      ),
    enabled: selectedId !== null,
  });

  const traces = tracesQuery.data ?? [];
  const selected = selectedQuery.data ?? traces.find((t) => t.trace_id === selectedId) ?? null;

  return (
    <section>
      <h2>Retrieval traces</h2>
      <p className="lede mt-1">
        Every hybrid search this engagement ran, with its full fusion record — keyword leg,
        semantic leg, RRF-fused ranking and reranked order — so a reviewer can re-perform
        the search and see exactly why each chunk ranked where it did.
      </p>
      {tracesQuery.isPending ? (
        <p className="muted">Loading retrieval traces…</p>
      ) : tracesQuery.isError ? (
        <div className="mt-4">
          <ErrorNotice error={tracesQuery.error} />
        </div>
      ) : traces.length === 0 ? (
        <p className="muted">No retrieval traces yet — run a hybrid search to create one.</p>
      ) : (
        <table className="data mt-4" aria-label="Retrieval traces">
          <thead>
            <tr>
              <th scope="col">Query</th>
              <th scope="col">Top k</th>
              <th scope="col">Rerank</th>
              <th scope="col">Reranker</th>
              <th scope="col">Created</th>
            </tr>
          </thead>
          <tbody>
            {traces.map((trace) => (
              <tr
                key={trace.trace_id}
                className={selected?.trace_id === trace.trace_id ? "row-selected" : undefined}
                onClick={() => setSelectedId(trace.trace_id)}
              >
                <td>{trace.query}</td>
                <td>{trace.top_k}</td>
                <td>{trace.rerank ? "Yes" : "No"}</td>
                <td className="mono">{trace.reranker ?? "—"}</td>
                <td className="text-xs">
                  {trace.created_at ? new Date(trace.created_at).toLocaleString("en-AU", { dateStyle: "medium", timeStyle: "short" }) : "—"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {selected ? (
        <div className="mt-4">
          <h3>Trace — &ldquo;{selected.query}&rdquo;</h3>
          {selectedQuery.isPending ? (
            <p className="muted">Loading trace detail…</p>
          ) : (
            <div className="grid gap-2.5">
              <TraceLeg title="Keyword leg" entries={selected.keyword} />
              <TraceLeg title="Semantic leg" entries={selected.semantic} />
              <TraceLeg title="RRF-fused ranking" entries={selected.fused} />
              {selected.reranked.length > 0 ? (
                <TraceLeg title="Reranked order" entries={selected.reranked} />
              ) : null}
            </div>
          )}
        </div>
      ) : null}
    </section>
  );
}

function TraceLeg({
  title,
  entries,
}: {
  title: string;
  entries: { chunk_id: string; score: number }[];
}) {
  return (
    <div className="card">
      <div className="kicker">{title}</div>
      {entries.length === 0 ? (
        <p className="muted mt-1.5">No chunks in this leg.</p>
      ) : (
        <ul className="mt-1.5 grid gap-1 text-[13px]">
          {entries.map((entry, index) => (
            <li key={`${entry.chunk_id}-${index}`} className="mono">
              {index + 1}. chunk {entry.chunk_id.slice(0, 8)}… — {entry.score.toFixed(4)}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
