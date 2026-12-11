"use client";

/**
 * Chunk viewer — what opens when a user clicks a `[chunk:<id>]` citation (Ray answers,
 * findings, search results). The chunk's own text IS the cited span, so it renders with
 * the highlighter treatment, above its audit-unit provenance: which invoice / contract
 * clause / statement line it is, and its page and line offsets in the source document.
 */
import React from "react";
import { useQuery } from "@tanstack/react-query";

import { bffGet } from "@/lib/client-api";
import type { ChunkDetail } from "@/lib/types";
import { ErrorNotice } from "@/components/ui";

export function ChunkViewer({
  engagementId,
  chunkId,
  onClose,
}: {
  engagementId: string;
  chunkId: string;
  onClose: () => void;
}) {
  const { data, isLoading, error } = useQuery({
    queryKey: ["chunk-detail", engagementId, chunkId],
    queryFn: () =>
      bffGet<ChunkDetail>(
        `/api/bff/engagements/${engagementId}/search/chunks/${chunkId}`,
      ),
  });

  return (
    <div className="notice mt-3" role="dialog" aria-label={`Cited chunk ${chunkId}`}>
      <div className="flex items-start justify-between gap-3">
        <div className="kicker">Cited chunk</div>
        <button className="btn" onClick={onClose} aria-label="Close chunk viewer">
          Close
        </button>
      </div>
      {isLoading ? <p className="muted mt-2">Loading chunk…</p> : null}
      {error ? (
        <div className="mt-2">
          <ErrorNotice error={error} />
        </div>
      ) : null}
      {data ? <ChunkDetailView detail={data} /> : null}
    </div>
  );
}

export function ChunkDetailView({ detail }: { detail: ChunkDetail }) {
  const provenance = [
    detail.unit_type
      ? `Unit: ${detail.unit_type}${detail.unit_ref ? ` ${detail.unit_ref}` : ""}`
      : null,
    detail.page_number !== null ? `Page ${detail.page_number}` : null,
    detail.line_start !== null
      ? `Lines ${detail.line_start}${detail.line_end !== null ? `–${detail.line_end}` : ""}`
      : null,
    `Document ${detail.document_id.slice(0, 8)}…`,
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    <div className="mt-2">
      <p className="muted text-[13px]">{provenance || "No provenance recorded for this chunk."}</p>
      <p className="mt-2 text-[13px] leading-relaxed">
        <span className="citation-span">{detail.text}</span>
      </p>
      <p className="muted mt-2 text-xs">
        Chunk <span className="mono">{detail.chunk_id}</span>
        {detail.char_start !== null && detail.char_end !== null
          ? ` · characters ${detail.char_start}–${detail.char_end}`
          : ""}
      </p>
    </div>
  );
}
